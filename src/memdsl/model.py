"""Domain-neutral memory records, symbol table, and workspace loading."""

from __future__ import annotations

import datetime as _dt
import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Tuple, Union

from memdsl._source_paths import source_directories
from memdsl.parser import (
    EDGE_EVENT_KINDS,
    EXPLICIT_EDGE_KINDS,
    Document,
    _SyntaxCache,
    parse_file,
)
from memdsl.schema import (
    SchemaError,
    WORKSPACE_SCHEMA_VERSION,
    TypeDescriptor,
    TypeRegistry,
    _lifecycle_issues,
    _structured_issues,
    registry_for_paths,
)

#: Relation field names recognized inside a `relations { ... }` block
#: or as top-level fields.
RELATION_FIELDS = {
    "supports", "refines", "depends_on", "part_of", "supersedes",
    "conflicts_with", "derived_from", "related_to", "revision_of",
}

ACTIVE_STATUSES = {"active"}
EXCLUDED_STATUSES = {"superseded", "retracted", "archived", "invalid"}
EDGE_INACTIVE_STATUSES = {
    "candidate", "disputed", "quarantined", "retracted", "superseded",
}
_EDGE_STATUSES = frozenset(EDGE_INACTIVE_STATUSES | ACTIVE_STATUSES)
_EDGE_TRANSITIONS = {"confirm": "active", "dispute": "disputed", "retract": "retracted",
                     "supersede": "superseded"}
EDGE_LIFECYCLE_ACTIONS = frozenset(_EDGE_TRANSITIONS)


_WIRE_DECLARATION_ALIASES = {"type": "kind", "claim": "claim_text", "rule": "claim_text"}


def _declaration_fields(item, *names):
    """Project only the requested source attributes for a specific wire contract."""
    result = {}
    for name in names:
        value = getattr(item, _WIRE_DECLARATION_ALIASES.get(name, name))
        result[name] = sorted(value) if name == "capabilities" else value
    return result


@dataclass
class Declaration:
    kind: str
    name: str
    fields: dict
    file: str
    line: int
    module: Optional[str] = None
    uses: Tuple[str, ...] = ()
    module_statements: Tuple[str, ...] = ()
    type_descriptor: Optional[TypeDescriptor] = field(default=None, repr=False)

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.name}"

    @property
    def type_name(self) -> str:
        return self.kind

    def field(self, name: str, default=None):
        if name in self.fields:
            return self.fields[name]
        if self.type_descriptor and name in self.type_descriptor.defaults:
            return self.type_descriptor.defaults[name]
        return default

    def _lifecycle_field(self, key, fallback=None):
        lifecycle = self.fields.get("lifecycle")
        if isinstance(lifecycle, dict) and key in lifecycle:
            return lifecycle[key]
        if key in self.fields:
            return self.fields[key]
        defaults = self.type_descriptor.defaults if self.type_descriptor else {}
        return defaults.get("lifecycle", {}).get(key, defaults.get(key, fallback))

    def _structured_issues(self):
        return _structured_issues(self.fields, self.type_descriptor.defaults if self.type_descriptor else None)

    @property
    def status(self) -> str:
        # Compilers, aliases and legacy checks consume status before lint runs.
        # Never let a malformed envelope inherit active authority. Keep the
        # unmodified source fields available to diagnostics and repair tools.
        if next(self._structured_issues(), None) is not None:
            return "invalid"
        return self._lifecycle_field("status", "active")

    @property
    def _potentially_active(self) -> bool:
        """An ambiguous status can require review, never execution."""
        status = self._lifecycle_field("status", "active")
        inactive = ("candidate", "superseded", "archived", "retracted")
        return status not in inactive or self.fields.get("status", status) not in inactive

    @property
    def force(self) -> Optional[str]:
        v = self.field("force")
        return str(v) if v is not None else None

    @property
    def subject(self) -> Optional[str]:
        v = self.field("subject")
        return str(v) if v is not None else None

    @property
    def scope(self) -> Optional[str]:
        v = self.field("scope")
        return str(v) if v is not None else None

    @property
    def confidence(self):
        return self.field("confidence")

    @property
    def lifecycle(self) -> dict:
        nested = self.fields.get("lifecycle")
        result = dict(nested) if isinstance(nested, dict) else {}
        for key in ("as_of", "valid_until"):
            value = self._lifecycle_field(key)
            if value is not None:
                result[key] = value
        result["status"] = self.status
        return result

    @property
    def access_policy(self) -> dict:
        value = self.field("access_policy", self.field("access"))
        return dict(value) if isinstance(value, dict) else {}

    @property
    def runtime_role(self) -> str:
        if self.type_descriptor is None:
            return "unknown"
        return self.type_descriptor.role_for(self.fields)

    @property
    def capabilities(self) -> frozenset:
        if self.type_descriptor is None:
            return frozenset()
        return self.type_descriptor.capabilities

    def has_capability(self, name: str) -> bool:
        return name in self.capabilities

    @property
    def claim_text(self) -> str:
        """The primary human-readable statement of this declaration."""
        if self.type_descriptor is not None:
            claim = self.type_descriptor.claim_for(self.fields)
            if claim:
                return claim
        for key in ("claim", "rule", "decision", "pattern", "summary"):
            v = self.fields.get(key)
            if isinstance(v, str):
                return v
        return ""

    @property
    def evidence(self) -> Optional[dict]:
        v = self.field("evidence")
        return v if isinstance(v, dict) else None

    def relations(self) -> Dict[str, List[str]]:
        """All relations declared on this declaration, normalized to lists."""
        out: Dict[str, List[str]] = {}
        sources = [self.fields]
        rel_block = self.field("relations")
        if isinstance(rel_block, dict):
            sources.append(rel_block)
        for src in sources:
            for key, value in src.items():
                if key in RELATION_FIELDS:
                    targets = value if isinstance(value, list) else [value]
                    out.setdefault(key, []).extend(str(t) for t in targets)
        return out

    def searchable_text(self) -> str:
        parts = [self.name.replace(".", " "), self.claim_text]
        subject = self.subject
        if subject:
            parts.append(subject.replace(".", " "))
        for key in ("aliases", "tags", "facets", "exceptions", "canonical_name", "about"):
            v = self.fields.get(key)
            if isinstance(v, list):
                parts.extend(str(x) for x in v)
            elif isinstance(v, str):
                parts.append(v)
        if self.type_descriptor:
            for key in self.type_descriptor.search_fields:
                value = self.field(key)
                if isinstance(value, list):
                    parts.extend(str(item) for item in value)
                elif isinstance(value, str):
                    parts.append(value)
        return " ".join(parts).lower()


@dataclass
class _EdgeSource:
    name: str
    fields: dict
    file: str
    line: int
    module: Optional[str] = None

    def _text_field(self, key: str) -> str:
        return str(self.fields.get(key, ""))

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.name}"

    @property
    def evidence(self) -> Optional[dict]:
        value = self.fields.get("evidence")
        return value if isinstance(value, dict) else None

    @property
    def lifecycle(self) -> dict:
        value = self.fields.get("lifecycle")
        result = dict(value) if isinstance(value, dict) else {}
        if "status" not in result:
            result["status"] = str(self.fields.get("status", self._default_status))
        return result

    @property
    def status(self) -> str:
        return str(self.lifecycle["status"])

    def has_capability(self, name: str) -> bool:
        return name in self.capabilities

    @property
    def force(self) -> Optional[str]:
        return None

    @property
    def subject(self) -> Optional[str]:
        return None

    def relations(self) -> Dict[str, List[str]]:
        return {}


@dataclass
class ExplicitEdge(_EdgeSource):
    """A stable, evidence-bearing relation between two declaration ids.

    ``relation_edge`` and ``explicit_edge`` are accepted source spellings, but
    both compile to the canonical identity ``relation_edge:<name>``.
    """

    source_kind: str = "relation_edge"
    _default_status = "candidate"

    @property
    def kind(self) -> str:
        return "relation_edge"

    @property
    def source_ref(self) -> str:
        return self._text_field("source")

    @property
    def declared_by_ref(self) -> str:
        return self._text_field("declared_by")

    @property
    def target_ref(self) -> str:
        return self._text_field("target")

    @property
    def relation(self) -> str:
        return self._text_field("relation")

    @property
    def runtime_role(self) -> str:
        return "edge"

    @property
    def capabilities(self) -> frozenset:
        return frozenset({"explicit_edge", "relation_edge"})

    @property
    def scope(self) -> Optional[str]:
        value = self.fields.get("scope")
        return str(value) if value is not None else None

    @property
    def access_policy(self) -> dict:
        value = self.fields.get("access_policy", self.fields.get("access"))
        return dict(value) if isinstance(value, dict) else {}


@dataclass
class EdgeLifecycleEvent(_EdgeSource):
    """Append-only confirm/dispute/retract/supersede event for one Edge."""

    source_kind: str = "relation_edge_event"
    _default_status = "active"

    @property
    def kind(self) -> str:
        return "relation_edge_event"

    @property
    def edge_ref(self) -> str:
        return self._text_field("edge")

    @property
    def action(self) -> str:
        return self._text_field("action")

    @property
    def event_at(self) -> str:
        return self._text_field("event_at")

    @property
    def replacement_ref(self) -> str:
        return self._text_field("replacement")

    @property
    def runtime_role(self) -> str:
        return "edge_event"

    @property
    def capabilities(self) -> frozenset:
        return frozenset({"explicit_edge", "relation_edge", "edge_lifecycle"})

    @property
    def scope(self) -> Optional[str]:
        return None

    @property
    def access_policy(self) -> dict:
        return {}


def _edge_lookup_id(reference: str) -> str:
    """Workspace and lifecycle lookups accept a bare name or a prefixed name."""
    return "relation_edge:" + str(reference or "").split(":", 1)[-1]


_EDGE_FIELDS = frozenset({
    "declared_by", "source", "target", "relation", "evidence", "lifecycle",
    "status", "scope", "access_policy", "access",
})
_EVENT_FIELDS = frozenset({
    "edge", "action", "event_at", "replacement", "evidence", "lifecycle", "status",
})


def _edge_envelope_issues(item, allowed, prefix, label, evidence_description, *, authority):
    if not allowed.issuperset(item.fields):
        unknown = set(item.fields) - allowed
        for name in unknown if authority else sorted(unknown):
            yield f"unknown_{prefix}_field", f"{label} does not allow field '{name}'"
    evidence = item.evidence
    if evidence is None or (authority and not isinstance(evidence, Mapping)):
        yield f"missing_{prefix}_evidence", f"{label} requires {evidence_description}"
    else:
        for key in ("source", "quote"):
            text = evidence.get(key)
            if not isinstance(text, str) or not text.strip():
                yield f"invalid_{prefix}_evidence", f"{label} evidence requires non-empty '{key}'"
    if not isinstance(item.fields.get("lifecycle"), dict):
        yield f"invalid_{prefix}_lifecycle", f"{label} requires a lifecycle block"
    else:
        for _, message in _lifecycle_issues(item.fields, _EDGE_STATUSES):
            yield f"invalid_{prefix}_lifecycle", f"{label} {message}"


def _edge_issues(edge, *, authority=False):
    label = f"explicit Edge '{edge.id}'"
    yield from _edge_envelope_issues(edge, _EDGE_FIELDS, "edge", label, "an evidence block", authority=authority)
    for key, value in (("declared_by", edge.declared_by_ref), ("source", edge.source_ref),
                       ("target", edge.target_ref), ("relation", edge.relation)):
        if not value and (key != "relation" or not authority):
            yield f"missing_edge_{key}", f"{label} requires field '{key}'"
        elif key != "relation" and ":" not in value:
            yield f"edge_{key}_requires_full_id", f"{label} {key} must be an exact full declaration id (type:name)"
    access = edge.fields.get("access_policy", edge.fields.get("access"))
    if access is None or (authority and access == {}):
        return
    # In-memory compilation accepts arbitrary mappings. A Source access block
    # inspected by the linter must be a dict, just like one read by the parser.
    if not isinstance(access, Mapping if authority else dict):
        yield "invalid_edge_access_policy", f"{label} access policy must be a block"
    else:
        bad = {key for key, value in access.items() if key not in {"readers", "writers", "reviewers"}
               or not isinstance(value, list) or any(not isinstance(v, str) for v in value)}
        if bad:
            details = "" if authority else ", ".join(sorted(bad))
            yield "invalid_edge_access_policy", f"{label} has invalid access field(s): {details}"


def _event_issues(event, *, authority=False):
    label = f"edge lifecycle event '{event.id}'"
    yield from _edge_envelope_issues(event, _EVENT_FIELDS, "edge_event", label, "evidence", authority=authority)
    if not event.edge_ref:
        yield "missing_edge_event_target", f"{label} requires field 'edge'"
    if event.action not in EDGE_LIFECYCLE_ACTIONS:
        yield "invalid_edge_event_action", f"{label} action must be one of {', '.join(sorted(EDGE_LIFECYCLE_ACTIONS))}"
    if not event.event_at:
        yield "missing_edge_event_at", f"{label} requires event_at"
    else:
        try:
            _dt.datetime.fromisoformat(event.event_at.replace("Z", "+00:00"))
        except ValueError:
            yield "invalid_edge_event_at", f"{label} event_at must be ISO-8601"
    if event.action == "supersede" and not event.replacement_ref:
        yield "missing_edge_replacement", f"{label} supersede requires replacement"
    if event.status != "active":
        yield "inactive_edge_event", f"{label} is not active and has no effect"


ReviewableSource = Union[Declaration, ExplicitEdge, EdgeLifecycleEvent]


@dataclass
class Workspace:
    declarations: List[Declaration] = field(default_factory=list)
    explicit_edges: List[ExplicitEdge] = field(default_factory=list)
    edge_events: List[EdgeLifecycleEvent] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    registry: TypeRegistry = field(default_factory=TypeRegistry.standard, repr=False)
    documents: List[Document] = field(default_factory=list, repr=False)
    schema_version: str = WORKSPACE_SCHEMA_VERSION
    linking_visibility: str = "legacy"
    enforcement_mode: str = "legacy"
    explicit_edges_enabled: bool = False

    # ---- construction ----

    @classmethod
    def load(
        cls,
        paths: Iterable[str],
        *,
        registry: Optional[TypeRegistry] = None,
    ) -> "Workspace":
        """Load one or more `.mem` files or directories (recursive)."""
        return cls._load_sources(paths, registry, parse_file)

    _source_loader = load

    @classmethod
    def _reload_sources(cls, paths, previous):
        # Hosts replacing load() keep their original one-argument contract.
        load = cls.load
        if load != cls._source_loader:
            return load(paths), {}
        syntax = _SyntaxCache(previous)
        return cls._load_sources(paths, None, syntax.read), syntax.entries

    @classmethod
    def _load_sources(cls, paths, registry, read):
        # Path argument order and filesystem traversal order are not semantic.
        # Normalize both so every path-backed compile sees the same source
        # occurrence order on Windows, POSIX, and reversed caller input.
        path_list = sorted(
            [str(path) for path in paths],
            key=lambda item: (
                os.path.normcase(os.path.abspath(item)),
                os.path.abspath(item),
                item,
            ),
        )
        resolved_registry = registry or registry_for_paths(path_list)
        ws = cls(
            registry=resolved_registry,
            schema_version=resolved_registry.workspace_schema_version,
            linking_visibility=resolved_registry.linking_visibility,
            enforcement_mode=resolved_registry.enforcement_mode,
            explicit_edges_enabled=resolved_registry.explicit_edges_enabled,
        )
        for path in path_list:
            if os.path.isdir(path):
                for root, dirs, names in source_directories(path, parallel_reads=os.name == "nt"):
                    dirs[:] = sorted(dirs)
                    for name in sorted(names):
                        if name.endswith(".mem"):
                            ws.add_document(read(os.path.join(root, name)))
            else:
                ws.add_document(read(path))
        return ws

    def add_document(self, doc: Document) -> None:
        if (
            (doc.explicit_edges or doc.edge_events)
            and not self.explicit_edges_enabled
        ):
            raise SchemaError(
                "first-class explicit Edge syntax requires memdsl.workspace.v3 "
                "with features.explicit_edges='experimental-v1'")
        self.documents.append(doc)
        self.files.append(doc.file)
        module_statements = tuple(
            statement.value for statement in doc.module_statements)
        for raw in doc.declarations:
            self.declarations.append(
                Declaration(kind=raw.kind, name=raw.name, fields=raw.fields,
                            file=raw.file, line=raw.line, module=raw.module,
                            uses=tuple(doc.uses),
                            module_statements=module_statements,
                            type_descriptor=self.registry.resolve(raw.kind))
            )
        for raw_items, target, source_type in (
            (doc.explicit_edges, self.explicit_edges, ExplicitEdge),
            (doc.edge_events, self.edge_events, EdgeLifecycleEvent),
        ):
            for raw in raw_items:
                target.append(source_type(raw.name, raw.fields, raw.file, raw.line,
                                          raw.module, source_kind=raw.kind))

    # ---- lookups ----

    def by_id(self, decl_id: str) -> Optional[Declaration]:
        for d in self.declarations:
            if d.id == decl_id or d.name == decl_id:
                return d
        return None

    def edge_by_id(self, edge_id: str) -> Optional[ExplicitEdge]:
        canonical = _edge_lookup_id(edge_id)
        matches = [item for item in self.explicit_edges if item.id == canonical]
        return matches[0] if len(matches) == 1 else None

    def reviewable_sources(self) -> List[ReviewableSource]:
        return list(self.declarations) + list(self.explicit_edges) + list(self.edge_events)

    def entities(self) -> List[Declaration]:
        return [d for d in self.declarations if d.runtime_role == "symbol"]

    def known_names(self) -> set:
        return {name for declaration in self.declarations
                for name in (declaration.name, declaration.id)}

    def known_symbols(self) -> set:
        """Symbol names plus their canonical names."""
        symbols = set()
        for e in self.entities():
            symbols.add(e.name)
            cn = e.fields.get("canonical_name")
            if isinstance(cn, str):
                symbols.add(cn)
        return symbols

    def alias_map(self) -> Dict[str, List[str]]:
        """Lowercased alias -> list of canonical symbols it may refer to."""
        amap: Dict[str, List[str]] = {}
        for e in self.entities():
            aliases = e.fields.get("aliases", [])
            if isinstance(aliases, list):
                for a in aliases:
                    amap.setdefault(str(a).lower(), []).append(e.name)
        return amap

    def resolve_alias(self, text: str) -> List[str]:
        """Resolve a natural-language mention to candidate symbols."""
        return self.alias_map().get(text.lower(), [])

    def active(self) -> List[Declaration]:
        return [d for d in self.declarations if d.status not in EXCLUDED_STATUSES]

    def superseded_ids(self) -> set:
        """Raw declared supersede target references, without authority rules.

        Read and enforcement surfaces must use ``memdsl.authority`` instead;
        this compatibility helper intentionally preserves source observation.
        """
        out = set()
        for d in self.declarations:
            out.update(d.relations().get("supersedes", []))
        return out
