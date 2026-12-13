"""Deterministic workspace compilation through experimental Phase 6.

``CompiledWorkspace`` and ``compile_workspace`` are public, rebuildable read
contracts. Their indexes remain derived products rather than authority:
Source stays normative, and compiler state can always be discarded and
rebuilt from :class:`memdsl.model.Workspace`.
"""

from __future__ import annotations

import datetime as _dt
import errno
import hashlib
import json
import os
import stat as _stat
from collections import Counter, defaultdict
from contextlib import ExitStack
from threading import Lock
from functools import cached_property, lru_cache
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

from memdsl._source_paths import SourceBindings, path_label, source_directories
from memdsl._wire import digest_json as _digest_json
from memdsl.lexical import LEXICAL_CONTRACT_VERSION, query_terms
from memdsl.model import (
    EDGE_LIFECYCLE_ACTIONS, _EDGE_TRANSITIONS, _edge_issues, _edge_lookup_id, _event_issues,
    Declaration,
    EdgeLifecycleEvent,
    ExplicitEdge,
    EXCLUDED_STATUSES,
    RELATION_FIELDS,
    Workspace,
)


COMPILER_CONTRACT_VERSION = "memdsl.compiler.phase5.v1"
EXPLICIT_EDGE_COMPILER_CONTRACT_VERSION = "memdsl.compiler.phase6.experimental.v1"


@dataclass(frozen=True)
class RelationDescriptor:
    """Internal structural contract for one built-in relation."""

    name: str
    acyclic: bool = False
    authority_effect: str = "none"


RELATION_REGISTRY = MappingProxyType({
    name: RelationDescriptor(
        name=name,
        acyclic=name in {"supersedes", "revision_of"},
        authority_effect="exclude_target" if name == "supersedes" else "none",
    )
    for name in sorted(RELATION_FIELDS)
})


@dataclass(frozen=True)
class CompilationDiagnostic:
    """One stable-code compiler/link diagnostic.

    Codes are the compatibility contract.  Messages may become clearer over
    time, but are deterministic for a fixed source workspace.
    """

    code: str
    severity: str
    message: str
    file: str
    line: int
    decl_id: Optional[str] = None
    related_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ReferenceResolution:
    """Deterministic result for a full-id or bare-name reference."""

    reference: str
    status: str
    declaration: Optional[Declaration] = None
    candidate_ids: Tuple[str, ...] = ()

    @property
    def target_id(self) -> Optional[str]:
        return self.declaration.id if self.declaration is not None else None


@dataclass(frozen=True)
class CompiledEdge:
    """One normalized relation occurrence derived from declaration source."""

    edge_id: str
    source_id: str
    relation: str
    target_ref: str
    target_id: Optional[str]
    status: str
    file: str
    line: int
    ordinal: int
    candidate_ids: Tuple[str, ...] = ()
    visibility: str = "legacy"
    record_id: str = ""
    declared_by_id: Optional[str] = None


@dataclass(frozen=True)
class CompiledEdgeLifecycleEvent:
    """One resolved append-only lifecycle event for an explicit Edge."""

    event_id: str
    edge_ref: str
    edge_id: Optional[str]
    action: str
    event_at: str
    status: str
    evidence: Mapping[str, object]
    replacement_ref: str
    replacement_id: Optional[str]
    file: str
    line: int


@dataclass(frozen=True)
class CompiledExplicitEdge:
    """Compiled first-class Edge with stable identity and lifecycle state."""

    edge_id: str
    record_id: str
    declared_by_ref: str
    declared_by_id: Optional[str]
    source_ref: str
    source_id: Optional[str]
    target_ref: str
    target_id: Optional[str]
    relation: str
    status: str
    lifecycle_status: str
    evidence: Mapping[str, object]
    lifecycle: Mapping[str, object]
    access_policy: Mapping[str, object]
    relation_stability: str
    authoritative: bool
    file: str
    line: int
    candidate_ids: Tuple[str, ...] = ()
    events: Tuple[CompiledEdgeLifecycleEvent, ...] = ()
    origin: str = "explicit_edge"

    @property
    def origin_ids(self) -> Tuple[str, ...]:
        return (self.record_id,)


@dataclass(frozen=True)
class UseResolution:
    """One deterministic document-level ``use`` resolution."""

    target: str
    status: str
    target_kind: str
    file: str
    line: int
    imported_modules: Tuple[str, ...] = ()
    imported_symbol_ids: Tuple[str, ...] = ()
    candidate_ids: Tuple[str, ...] = ()


DeclarationIndex = Mapping[str, Tuple[Declaration, ...]]
EdgeIndex = Mapping[str, Tuple[CompiledEdge, ...]]
ExplicitEdgeIndex = Mapping[str, Tuple[CompiledExplicitEdge, ...]]


def _resolve_reference(reference, occurrences, names) -> ReferenceResolution:
    if not isinstance(reference, str) or not reference:
        return ReferenceResolution(str(reference or ""), "not_found")
    if ":" in reference:
        candidates = occurrences.get(reference, ())
        if not candidates:
            alternatives = names.get(reference.split(":", 1)[1], ())
            if alternatives:
                return ReferenceResolution(
                    reference, "kind_mismatch",
                    candidate_ids=tuple(item.id for item in alternatives))
    else:
        candidates = names.get(reference, ())
    ids = tuple(item.id for item in candidates)
    if len(candidates) == 1:
        return ReferenceResolution(reference, "resolved", candidates[0], ids)
    if candidates:
        return ReferenceResolution(reference, "ambiguous", candidate_ids=ids)
    return ReferenceResolution(reference, "not_found")


@dataclass(frozen=True)
class CompiledWorkspace:
    """Public immutable, rebuildable index handle over one source workspace.

    Source declarations remain the normative authority; this handle and its
    indexes can be discarded and deterministically rebuilt from that source.
    """

    source_fingerprint: str
    declarations: Tuple[Declaration, ...]
    occurrences_by_id: DeclarationIndex
    resolved_by_id: Mapping[str, Declaration]
    by_name: DeclarationIndex
    by_module: DeclarationIndex
    by_type: DeclarationIndex
    by_runtime_role: DeclarationIndex
    by_status: DeclarationIndex
    by_subject: DeclarationIndex
    by_scope: DeclarationIndex
    aliases: DeclarationIndex
    searchable_declarations: Tuple[Declaration, ...]
    lexical_terms: DeclarationIndex
    outgoing: EdgeIndex
    incoming: EdgeIndex
    uses_by_file: Mapping[str, Tuple[UseResolution, ...]]
    workspace_schema_version: str
    linking_visibility: str
    enforcement_mode: str
    dialect_mapping_types: Tuple[str, ...]
    dialect_aliases: Mapping[str, Tuple[str, ...]]
    dialect_targets: Mapping[str, Tuple[str, ...]]
    diagnostics: Tuple[CompilationDiagnostic, ...]
    revision_cycle_edge_ids: frozenset
    authoritative_supersedes: Tuple[CompiledEdge, ...]
    explicit_edges: Tuple[CompiledExplicitEdge, ...]
    explicit_edges_by_id: Mapping[str, CompiledExplicitEdge]
    explicit_outgoing: ExplicitEdgeIndex
    explicit_incoming: ExplicitEdgeIndex
    authoritative_explicit_edges: Tuple[CompiledExplicitEdge, ...]
    edge_events_by_edge: Mapping[str, Tuple[CompiledEdgeLifecycleEvent, ...]]
    edge_relation_registry: Mapping[str, object]
    _legacy_incoming: EdgeIndex = field(repr=False, compare=False)
    _first_by_id: Mapping[str, Declaration] = field(repr=False, compare=False)
    _first_by_name: Mapping[str, Declaration] = field(repr=False, compare=False)
    _subject_routable: Mapping[int, bool] = field(repr=False, compare=False)
    workspace: Workspace = field(repr=False, compare=False)

    @property
    def files(self) -> Tuple[str, ...]:
        return tuple(self.workspace.files)

    @property
    def registry(self):
        return self.workspace.registry

    def resolve_reference(self, reference: str) -> ReferenceResolution:
        """Resolve exact full ids or unique bare names without suffix fallback."""
        return _resolve_reference(reference, self.occurrences_by_id, self.by_name)

    def first_occurrence(self, reference: str) -> Optional[Declaration]:
        """Preserve the v0.6 first-match read behavior through an index.

        This compatibility lookup is intentionally separate from
        :meth:`resolve_reference`.  Compiler linking and authority must never
        use it because duplicate ids and ambiguous bare names are unresolved.
        """
        if not isinstance(reference, str) or not reference:
            return None
        if ":" in reference:
            return self._first_by_id.get(reference)
        return self._first_by_name.get(reference)

    def legacy_incoming(self, declaration: Declaration) -> Tuple[CompiledEdge, ...]:
        """Return the v0.6 explain-compatible incoming relation projection."""
        return tuple(
            edge for edge in self._legacy_incoming.get(declaration.id, ())
            if edge.source_id != declaration.id
        )

    def subject_is_routable(self, declaration: Declaration) -> bool:
        """Whether this declaration's subject may affect strict alias routing."""
        return self._subject_routable.get(id(declaration), True)

    @cached_property
    def _successors(self) -> Mapping[str, Tuple[str, ...]]:
        by_target = defaultdict(set)
        for edge in self.authoritative_supersedes:
            if edge.target_id is not None:
                by_target[edge.target_id].add(edge.source_id)
        return MappingProxyType({
            target: tuple(sorted(values)) for target, values in by_target.items()
        })


def _supersession_walk(compiled: CompiledWorkspace, target_id: str, can_follow=None):
    """Yield each reachable successor once, even after a many-parent join."""
    def successors(key):
        ids = compiled._successors.get(key, ())
        return ids if can_follow is None else tuple(x for x in ids if can_follow(x))

    queue = list(successors(target_id))
    seen = {target_id}
    while queue:
        current = queue.pop()
        if current not in seen:
            seen.add(current)
            children = successors(current)
            yield current, children
            queue.extend(children)


def supersession_heads(
    compiled: CompiledWorkspace, target_id: str, *,
    can_follow: Optional[Callable[[str], bool]] = None,
) -> Tuple[str, ...]:
    """Terminal successors of a full ID, or () if none.

    Pure topology over the active, uniquely linked, acyclic supersedes graph.
    A single terminal successor proves convergence, not permission or approval.
    Optional can_follow(full_id) prunes paths before traversing them. Consumers
    must separately check the current view and the chain of evidence.
    """
    return tuple(sorted(
        key for key, children in _supersession_walk(compiled, target_id, can_follow)
        if not children
    ))


WorkspaceInput = Union[Workspace, CompiledWorkspace]


def ensure_compiled(source: WorkspaceInput) -> CompiledWorkspace:
    """Return ``source`` as a compiled workspace, compiling only if needed."""
    if isinstance(source, CompiledWorkspace):
        return source
    return compile_workspace(source)


def compile_workspace(
    source: Union[Workspace, Iterable[str], str, os.PathLike],
    *,
    paths: Optional[Sequence[str]] = None,
) -> CompiledWorkspace:
    """Compile a path-backed or pure in-memory workspace deterministically."""
    path_list: Tuple[str, ...]
    if isinstance(source, Workspace):
        workspace = source
        path_list = _normalized_paths(paths or ())
    else:
        raw_paths = [source] if isinstance(source, (str, os.PathLike)) else source
        path_list = _normalized_paths(raw_paths)
        workspace = Workspace.load(path_list)

    fingerprint = _compiled_fingerprint(workspace, path_list)
    declarations = tuple(workspace.declarations)

    postings = {
        name: defaultdict(list) for name in (
            "occurrences_by_id", "by_name", "by_module", "by_type", "by_runtime_role",
            "by_status", "by_subject", "by_scope", "aliases", "lexical_terms")
    }
    occurrences_by_id = postings["occurrences_by_id"]
    searchable_declarations = []
    # Legacy first-occurrence lookup follows source order. Every posting list
    # instead follows this single canonical traversal, including duplicate IDs.
    first_by_id: Dict[str, Declaration] = {}
    first_by_name: Dict[str, Declaration] = {}
    for declaration in declarations:
        identifier = declaration.id
        first_by_id.setdefault(identifier, declaration)
        first_by_name.setdefault(declaration.name, declaration)
        occurrences_by_id[identifier].append(declaration)
    ordered = []
    for identifier in sorted(occurrences_by_id):
        occurrences = occurrences_by_id[identifier]
        if len(occurrences) > 1:
            occurrences.sort(key=_declaration_sort_key)
        ordered.extend(occurrences)
    active_symbols_by_name: Dict[str, List[Declaration]] = defaultdict(list)
    for declaration in ordered:
        role = declaration.runtime_role
        status = declaration.status
        subject = declaration.subject
        scope = declaration.scope
        postings["by_name"][declaration.name].append(declaration)
        postings["by_module"][declaration.module or ""].append(declaration)
        postings["by_type"][declaration.kind].append(declaration)
        postings["by_runtime_role"][role].append(declaration)
        postings["by_status"][status].append(declaration)
        if subject:
            postings["by_subject"][subject].append(declaration)
        if scope:
            postings["by_scope"][scope].append(declaration)
        if role == "symbol":
            if status == "active" and status not in EXCLUDED_STATUSES:
                active_symbols_by_name[declaration.name].append(declaration)
            raw_aliases = declaration.fields.get("aliases", [])
            if isinstance(raw_aliases, list):
                for alias in raw_aliases:
                    postings["aliases"][str(alias).lower()].append(declaration)
        elif declaration.has_capability("searchable"):
            searchable_declarations.append(declaration)
            for term in dict.fromkeys(query_terms(declaration.searchable_text())):
                postings["lexical_terms"][term].append(declaration)

    declaration_indexes = {name: _freeze_index(index) for name, index in postings.items()}
    frozen_occurrences = declaration_indexes["occurrences_by_id"]
    frozen_names = declaration_indexes["by_name"]
    diagnostics: List[CompilationDiagnostic] = []
    resolved_by_id = _unique_sources(frozen_occurrences, diagnostics, "duplicate_declaration_id")

    def resolve(reference: str) -> ReferenceResolution:
        return _resolve_reference(reference, frozen_occurrences, frozen_names)

    uses_by_file, visibility_by_declaration = _compile_use_visibility(
        workspace=workspace,
        declarations=declarations,
        by_module=declaration_indexes["by_module"],
        active_symbols_by_name=active_symbols_by_name,
        diagnostics=diagnostics,
    )

    def visible(source: Declaration, target: Declaration) -> bool:
        if workspace.linking_visibility == "legacy":
            return True
        if source.module == target.module:
            return True
        imported_modules, imported_symbols = visibility_by_declaration.get(
            id(source), (frozenset(), frozenset()))
        return bool(
            (target.module or "") in imported_modules
            or id(target) in imported_symbols
        )

    outgoing: Dict[str, list] = defaultdict(list)
    incoming: Dict[str, list] = defaultdict(list)
    legacy_incoming: Dict[str, list] = defaultdict(list)
    source_occurrences = None
    for declaration in declarations:
        ordinal = 0
        for relation, targets in declaration.relations().items():
            for target_ref in targets:
                if source_occurrences is None:
                    source_occurrences = {id(item): i for i, item in enumerate(ordered)}
                resolution = resolve(target_ref)
                visibility = "legacy"
                edge_status = resolution.status
                target_id = resolution.target_id
                candidate_ids = resolution.candidate_ids
                if resolution.declaration is not None:
                    is_visible = visible(declaration, resolution.declaration)
                    visibility = "visible" if is_visible else "violation"
                    if not is_visible:
                        diagnostics.append(_visibility_diagnostic(
                            workspace, declaration, resolution.declaration,
                            f"relation '{relation}' target '{target_ref}'", use="module or symbol"))
                        if workspace.linking_visibility == "strict":
                            edge_status = "visibility_violation"
                            target_id = None
                            candidate_ids = (resolution.declaration.id,)
                edge = CompiledEdge(
                    edge_id=_edge_id(
                        declaration,
                        relation,
                        target_ref,
                        ordinal,
                        source_occurrences[id(declaration)],
                    ),
                    source_id=declaration.id,
                    relation=relation,
                    target_ref=target_ref,
                    target_id=target_id,
                    status=edge_status,
                    file=declaration.file,
                    line=declaration.line,
                    ordinal=ordinal,
                    candidate_ids=candidate_ids,
                    visibility=visibility,
                    record_id=declaration.id,
                    declared_by_id=declaration.id,
                )
                outgoing[declaration.id].append(edge)
                if edge.target_id is not None:
                    incoming[edge.target_id].append(edge)

                # Preserve the v0.6 explain projection without rescanning all
                # declarations.  Full ids match exactly; bare names fan out to
                # every legacy name match even when compiler linking marks the
                # reference ambiguous.
                legacy_targets = (
                    ()
                    if edge.status == "visibility_violation"
                    else frozen_occurrences.get(target_ref, ())
                    if ":" in target_ref
                    else frozen_names.get(target_ref, ())
                )
                for target_id in dict.fromkeys(item.id for item in legacy_targets):
                    legacy_incoming[target_id].append(edge)
                ordinal += 1

    frozen_outgoing = _freeze_index(outgoing, _edge_sort_key)
    frozen_incoming = _freeze_index(incoming, _edge_sort_key)
    all_edges = tuple(
        edge for edges in frozen_outgoing.values() for edge in edges)
    revision_edges = tuple(
        edge for edge in all_edges
        if RELATION_REGISTRY[edge.relation].acyclic
        if edge.status == "resolved"
        if edge.source_id in resolved_by_id
    )
    revision_cycles = _edges_by_cycle(revision_edges)
    revision_cycle_edge_ids = frozenset(
        edge.edge_id for group in revision_cycles.values() for edge in group)

    active_revision_edges = tuple(
        edge for edge in revision_edges
        if resolved_by_id[edge.source_id].status == "active"
        and resolved_by_id[edge.source_id].status not in EXCLUDED_STATUSES
    )
    if len(active_revision_edges) == len(revision_edges):
        authority_cycle_edge_ids = revision_cycle_edge_ids
    else:
        authority_cycle_edge_ids = frozenset(
            edge.edge_id for group in _edges_by_cycle(active_revision_edges).values()
            for edge in group)
    authoritative_supersedes = tuple(
        edge for edge in active_revision_edges
        if edge.relation == "supersedes" and edge.edge_id not in authority_cycle_edge_ids
    )
    explicit_indexes = _compile_explicit_edges(
        workspace=workspace, resolve=resolve, diagnostics=diagnostics)
    subject_routable = _compile_subject_visibility(
        workspace=workspace,
        declarations=declarations,
        active_symbols_by_name=active_symbols_by_name,
        visible=visible,
        diagnostics=diagnostics,
    )
    dialect_indexes = _compile_dialect_mappings(
        workspace=workspace,
        declarations=declarations,
        active_symbols_by_name=active_symbols_by_name,
        authoritative_supersedes=authoritative_supersedes,
        visible=visible,
        diagnostics=diagnostics,
    )
    _compile_diagnostics(
        declarations=declarations,
        edges=all_edges,
        revision_cycles=revision_cycles,
        authoritative_supersedes=authoritative_supersedes,
        diagnostics=diagnostics,
    )

    return CompiledWorkspace(
        source_fingerprint=fingerprint,
        declarations=declarations,
        resolved_by_id=resolved_by_id,
        **declaration_indexes,
        searchable_declarations=tuple(searchable_declarations),
        outgoing=frozen_outgoing,
        incoming=frozen_incoming,
        uses_by_file=uses_by_file,
        workspace_schema_version=workspace.schema_version,
        linking_visibility=workspace.linking_visibility,
        enforcement_mode=workspace.enforcement_mode,
        **dialect_indexes,
        diagnostics=tuple(sorted(diagnostics, key=_diagnostic_sort_key)),
        revision_cycle_edge_ids=revision_cycle_edge_ids,
        authoritative_supersedes=authoritative_supersedes,
        **explicit_indexes,
        edge_relation_registry=MappingProxyType({
            descriptor.name: descriptor
            for descriptor in workspace.registry.edge_relation_descriptors()
        }),
        _legacy_incoming=_freeze_index(legacy_incoming),
        _first_by_id=MappingProxyType(dict(first_by_id)),
        _first_by_name=MappingProxyType(dict(first_by_name)),
        _subject_routable=MappingProxyType(dict(subject_routable)),
        workspace=workspace,
    )


def _compile_explicit_edges(
    *,
    workspace: Workspace,
    resolve,
    diagnostics: List[CompilationDiagnostic],
) -> dict:
    """Compile Phase 6 explicit Edges without changing legacy node authority."""
    occurrences: Dict[str, List[ExplicitEdge]] = defaultdict(list)
    for edge in workspace.explicit_edges:
        occurrences[edge.id].append(edge)
    unique_edges = _unique_sources(occurrences, diagnostics, "duplicate_explicit_edge_id",
                                   order=_source_item_sort_key)

    event_counts = Counter(event.id for event in workspace.edge_events)
    valid_event_keys = {
        (event.file, event.line, event.id)
        for event in workspace.edge_events
        if event_counts[event.id] == 1
        if not any(_event_issues(event, authority=True))
    }

    def resolve_edge(reference: str) -> Tuple[Optional[str], Tuple[str, ...], str]:
        canonical = _edge_lookup_id(reference)
        if canonical in unique_edges:
            return canonical, (canonical,), "resolved"
        if canonical in occurrences:
            return None, (canonical,), "ambiguous"
        return None, (), "not_found"

    events_by_edge: Dict[str, List[CompiledEdgeLifecycleEvent]] = {}
    for event in workspace.edge_events:
        edge_id, candidates, edge_status = resolve_edge(event.edge_ref)
        replacement_id: Optional[str] = None
        replacement_status = "resolved"
        if event.action == "supersede":
            replacement_id, _, replacement_status = resolve_edge(event.replacement_ref)
        compiled_event = CompiledEdgeLifecycleEvent(
            event_id=event.id,
            edge_ref=event.edge_ref,
            edge_id=edge_id,
            action=event.action,
            event_at=event.event_at,
            status=event.status,
            evidence=MappingProxyType(dict(event.evidence or {})),
            replacement_ref=event.replacement_ref,
            replacement_id=replacement_id,
            file=event.file,
            line=event.line,
        )
        if edge_id is not None:
            events_by_edge.setdefault(edge_id, []).append(compiled_event)
        if edge_status != "resolved":
            diagnostics.append(_source_diagnostic(
                event, "unresolved_edge_event_target"
                if edge_status == "not_found" else "ambiguous_edge_event_target",
                f"edge lifecycle event '{event.id}' cannot resolve Edge "
                f"'{event.edge_ref}'",
                related_ids=candidates))
        if event.action == "supersede" and replacement_status != "resolved":
            diagnostics.append(_source_diagnostic(
                event, "unresolved_edge_replacement",
                f"edge lifecycle event '{event.id}' cannot resolve replacement "
                f"Edge '{event.replacement_ref}'"))

    frozen_events = MappingProxyType({
        edge_id: _ordered_edge_events(events, valid_event_keys)
        for edge_id, events in sorted(events_by_edge.items())
    })

    outgoing: Dict[str, list] = defaultdict(list)
    incoming: Dict[str, list] = defaultdict(list)
    by_id: Dict[str, CompiledExplicitEdge] = {}
    for edge_id, edge in sorted(unique_edges.items()):
        source_resolution = resolve(edge.source_ref)
        target_resolution = resolve(edge.target_ref)
        declared_by_resolution = resolve(edge.declared_by_ref)
        relation_descriptor = workspace.registry.resolve_edge_relation(edge.relation)
        resolution_status = "resolved"
        candidates = tuple(sorted(set(
            declared_by_resolution.candidate_ids
            + source_resolution.candidate_ids
            + target_resolution.candidate_ids
        )))
        if relation_descriptor is None:
            resolution_status = "unknown_relation"
        elif declared_by_resolution.status != "resolved":
            resolution_status = f"declared_by_{declared_by_resolution.status}"
        elif source_resolution.status != "resolved":
            resolution_status = f"source_{source_resolution.status}"
        elif target_resolution.status != "resolved":
            resolution_status = f"target_{target_resolution.status}"

        lifecycle_status = edge.status
        applied_events = []
        lifecycle = dict(edge.lifecycle)
        for event in frozen_events.get(edge_id, ()):
            if (
                (event.file, event.line, event.event_id) not in valid_event_keys
                or event.status != "active"
                or event.action not in EDGE_LIFECYCLE_ACTIONS
            ):
                continue
            if event.action != "supersede" or event.replacement_id:
                lifecycle_status = _EDGE_TRANSITIONS[event.action]
                if event.action == "supersede":
                    lifecycle["superseded_by"] = event.replacement_id
            lifecycle["last_event"] = event.event_id
            lifecycle["last_event_at"] = event.event_at
            applied_events.append(event)
        lifecycle["status"] = lifecycle_status

        source_decl = source_resolution.declaration
        target_decl = target_resolution.declaration
        endpoint_active = bool(
            source_decl is not None
            and target_decl is not None
            and source_decl.status == "active"
            and target_decl.status == "active"
            and source_decl.status not in EXCLUDED_STATUSES
            and target_decl.status not in EXCLUDED_STATUSES
        )
        authoritative = bool(
            resolution_status == "resolved"
            and lifecycle_status == "active"
            and endpoint_active
            and not any(_edge_issues(edge, authority=True))
        )
        item = CompiledExplicitEdge(
            edge_id=edge_id,
            record_id=edge_id,
            declared_by_ref=edge.declared_by_ref,
            declared_by_id=declared_by_resolution.target_id,
            source_ref=edge.source_ref,
            source_id=source_resolution.target_id,
            target_ref=edge.target_ref,
            target_id=target_resolution.target_id,
            relation=edge.relation,
            status=resolution_status,
            lifecycle_status=lifecycle_status,
            evidence=MappingProxyType(dict(edge.evidence or {})),
            lifecycle=MappingProxyType(lifecycle),
            access_policy=MappingProxyType(dict(edge.access_policy)),
            relation_stability=(
                relation_descriptor.stability if relation_descriptor else "unknown"),
            authoritative=authoritative,
            file=edge.file,
            line=edge.line,
            candidate_ids=candidates,
            events=tuple(applied_events),
        )
        by_id[edge_id] = item
        if resolution_status != "resolved":
            code = {
                "unknown_relation": "unknown_edge_relation",
                "declared_by_ambiguous": "ambiguous_edge_declared_by",
                "declared_by_kind_mismatch": "edge_declared_by_kind_mismatch",
                "declared_by_not_found": "unresolved_edge_declared_by",
                "source_ambiguous": "ambiguous_edge_source",
                "source_kind_mismatch": "edge_source_kind_mismatch",
                "source_not_found": "unresolved_edge_source",
                "target_ambiguous": "ambiguous_edge_target",
                "target_kind_mismatch": "edge_target_kind_mismatch",
                "target_not_found": "unresolved_edge_target",
            }.get(resolution_status, "invalid_explicit_edge")
            diagnostics.append(_source_diagnostic(
                edge, code,
                f"explicit Edge '{edge_id}' could not compile: {resolution_status}",
                related_ids=candidates))
        if authoritative and item.source_id and item.target_id:
            outgoing[item.source_id].append(item)
            incoming[item.target_id].append(item)

    return {
        "explicit_edges": tuple(by_id.values()),
        "explicit_edges_by_id": MappingProxyType(by_id),
        "explicit_outgoing": _freeze_index(outgoing, _compiled_explicit_edge_sort_key),
        "explicit_incoming": _freeze_index(incoming, _compiled_explicit_edge_sort_key),
        "authoritative_explicit_edges": tuple(item for item in by_id.values() if item.authoritative),
        "edge_events_by_edge": frozen_events,
    }


def _unique_sources(occurrences, diagnostics, code, *, order=None):
    """Resolve only unique ids. Report every duplicate against the canonical first occurrence."""
    unique = {}
    for identifier, items in occurrences.items():
        if len(items) == 1:
            unique[identifier] = items[0]
            continue
        ordered = sorted(items, key=order) if order else items
        first = ordered[0]
        for duplicate in ordered[1:]:
            diagnostics.append(_source_diagnostic(
                duplicate, code, f"'{identifier}' already declared at {first.file}:{first.line}",
                related_ids=(identifier,)))
    return MappingProxyType(unique)


def _source_diagnostic(source, code, message, *, severity="error", related_ids=()):
    """Keep diagnostics on the declaring occurrence, including compiled relation sources."""
    owner_id = source.source_id if isinstance(source, CompiledEdge) else source.id
    return CompilationDiagnostic(
        code, severity, message, source.file, source.line, owner_id, related_ids)


def _visibility_diagnostic(workspace, source, target, reference, *, use="symbol"):
    return _source_diagnostic(
        source, "visibility_violation",
        f"{reference} is outside module '{source.module or '(none)'}'; add an exact {use} use",
        severity="error" if workspace.linking_visibility == "strict" else "warning",
        related_ids=(target.id,))


class _UseContext(NamedTuple):
    file: str
    module: str
    uses: Tuple[str, ...]
    module_names: Tuple[str, ...]


def _compile_use_visibility(
    *,
    workspace: Workspace,
    declarations: Tuple[Declaration, ...],
    by_module: Mapping[str, Sequence[Declaration]],
    active_symbols_by_name: Mapping[str, Sequence[Declaration]],
    diagnostics: List[CompilationDiagnostic],
) -> Tuple[Mapping[str, Tuple[UseResolution, ...]], Mapping[int, Tuple[frozenset, frozenset]]]:
    """Resolve uses once per document or matching in-memory declaration context."""
    locations = {}
    for doc in workspace.documents:
        ctx = _UseContext(str(doc.file), doc.module or "", tuple(doc.uses),
                          tuple(s.value for s in doc.module_statements))
        locations[ctx] = (tuple(s.line for s in doc.use_statements),
                          tuple(s.line for s in doc.module_statements))

    owners = {}
    mode = workspace.linking_visibility
    uses_by_file: Dict[str, List[UseResolution]] = {}
    for declaration in declarations:
        if mode == "legacy" and not declaration.uses:
            # Legacy workspaces never consult per-declaration visibility.
            uses_by_file.setdefault(str(declaration.file), [])
            continue
        ctx = _UseContext(str(declaration.file), declaration.module or "",
                          tuple(declaration.uses), tuple(declaration.module_statements))
        if mode != "legacy":
            owners[id(declaration)] = ctx
        if ctx not in locations:
            locations[ctx] = ((declaration.line,) * len(ctx.uses),
                              (declaration.line,) * len(ctx.module_names))

    module_names = {name for name in by_module if name}
    context_imports = {}

    def resolve_use(file: str, target: str, line: int, may_import: bool) -> UseResolution:
        if mode == "legacy":
            return UseResolution(target, "recorded", "", file, line)

        module_match = target in module_names
        symbols = active_symbols_by_name.get(target, ())
        candidates = [item.id for item in symbols]
        if module_match:
            candidates.append(f"module:{target}")
        candidate_ids = tuple(sorted(candidates))
        if "*" in target:
            status, code = "unsupported_wildcard", "unsupported_use_wildcard"
            message = (f"use target '{target}' uses a wildcard; Phase 4 supports "
                       "only exact module or active symbol names")
        elif (module_match and symbols) or len(symbols) > 1:
            status, code = "ambiguous", "ambiguous_use_target"
            message = f"use target '{target}' is ambiguous between: " + ", ".join(candidate_ids)
        elif module_match:
            return UseResolution(target, "resolved", "module", file, line,
                                 imported_modules=(target,) if may_import else (),
                                 candidate_ids=candidate_ids)
        elif symbols:
            return UseResolution(target, "resolved", "symbol", file, line,
                                 imported_symbol_ids=(symbols[0].id,) if may_import else (),
                                 candidate_ids=candidate_ids)
        else:
            status, code = "not_found", "unresolved_use_target"
            message = f"use target '{target}' is not an exact module or active symbol name"
        severity = "error" if mode == "strict" else "warning"
        diagnostics.append(CompilationDiagnostic(
            code, severity, message, file, line, related_ids=candidate_ids))
        return UseResolution(target, status, "", file, line, candidate_ids=candidate_ids)

    for ctx, (use_lines, module_lines) in sorted(locations.items()):
        multiple = len(module_lines) > 1
        if mode != "legacy" and multiple:
            diagnostics.append(CompilationDiagnostic(
                "multiple_module_statements", "error" if mode == "strict" else "warning",
                "workspace v2 allows at most one module statement per source "
                "file; split the file or keep one module declaration", ctx.file, module_lines[1]))
        may_import = not (mode == "strict" and multiple)
        resolved = uses_by_file.setdefault(ctx.file, [])
        modules, symbols = set(), set()
        for i, target in enumerate(ctx.uses):
            line = use_lines[i] if i < len(use_lines) else 0
            use = resolve_use(ctx.file, target, line, may_import)
            resolved.append(use)
            modules.update(use.imported_modules)
            if use.imported_symbol_ids:
                symbols.add(id(active_symbols_by_name[target][0]))
        context_imports[ctx] = frozenset(modules), frozenset(symbols)

    visibility = {owner: context_imports[ctx] for owner, ctx in owners.items()}
    return _freeze_index(uses_by_file, _use_sort_key), visibility


def _compile_subject_visibility(
    *,
    workspace: Workspace,
    declarations: Tuple[Declaration, ...],
    active_symbols_by_name: Mapping[str, Sequence[Declaration]],
    visible,
    diagnostics: List[CompilationDiagnostic],
) -> Dict[int, bool]:
    routable: Dict[int, bool] = {}
    if workspace.linking_visibility == "legacy":
        return routable  # subject_is_routable defaults to true
    for declaration in declarations:
        if not declaration.subject:
            continue
        candidates = tuple(active_symbols_by_name.get(declaration.subject, ()))
        if len(candidates) != 1:
            routable[id(declaration)] = workspace.linking_visibility != "strict"
            continue
        is_visible = visible(declaration, candidates[0])
        routable[id(declaration)] = (
            is_visible or workspace.linking_visibility != "strict")
        if not is_visible:
            diagnostics.append(_visibility_diagnostic(
                workspace, declaration, candidates[0],
                f"subject '{declaration.subject}'"))
    return routable


def _compile_dialect_mappings(
    *,
    workspace: Workspace,
    declarations: Tuple[Declaration, ...],
    active_symbols_by_name: Mapping[str, Sequence[Declaration]],
    authoritative_supersedes: Tuple[CompiledEdge, ...],
    visible,
    diagnostics: List[CompilationDiagnostic],
) -> dict:
    mapping_types = tuple(sorted(
        descriptor.name
        for descriptor in workspace.registry.descriptors()
        if descriptor.has_capability("dialect_mapping")
    ))
    dialect_aliases: Dict[str, Tuple[str, ...]] = {}
    dialect_targets: Dict[str, Tuple[str, ...]] = {}
    indexes = {
        "dialect_mapping_types": mapping_types,
        "dialect_aliases": MappingProxyType(dialect_aliases),
        "dialect_targets": MappingProxyType(dialect_targets),
    }
    if not mapping_types:
        return indexes

    superseded_ids = {
        edge.target_id for edge in authoritative_supersedes if edge.target_id}
    id_counts: Dict[str, int] = {}
    direct_routing: Dict[str, Set[str]] = {}
    direct_public: Dict[str, Set[str]] = {}
    for declaration in declarations:
        id_counts[declaration.id] = id_counts.get(declaration.id, 0) + 1
        if (
            declaration.runtime_role != "symbol"
            or declaration.status != "active"
            or declaration.status in EXCLUDED_STATUSES
            or declaration.id in superseded_ids
        ):
            continue
        aliases = declaration.fields.get("aliases")
        if not isinstance(aliases, list):
            continue
        for alias in aliases:
            phrase = str(alias).strip().lower()
            if not phrase:
                continue
            direct_routing.setdefault(phrase, set()).add(declaration.name)
            if not declaration.access_policy:
                direct_public.setdefault(phrase, set()).add(declaration.name)

    mapping_targets: Dict[str, Set[str]] = {}
    mapping_sources: Dict[str, List[Declaration]] = {}
    for declaration in declarations:
        descriptor = declaration.type_descriptor
        if descriptor is None or not descriptor.has_capability("dialect_mapping"):
            continue
        target = declaration.field("target")
        phrases = declaration.field("phrases")
        polarity = declaration.field("polarity", "positive")
        valid_phrases = (
            isinstance(phrases, list)
            and bool(phrases)
            and all(isinstance(item, str) and item.strip() for item in phrases)
        )
        if (
            not isinstance(target, str)
            or not target.strip()
            or not valid_phrases
            or declaration.evidence is None
        ):
            diagnostics.append(_source_diagnostic(
                declaration, "invalid_dialect_mapping",
                f"dialect mapping '{declaration.id}' requires a non-empty "
                "string target, a non-empty list of string phrases, and an "
                "evidence block"))
            continue
        if polarity != "positive":
            diagnostics.append(_source_diagnostic(
                declaration, "unsupported_dialect_polarity",
                f"dialect mapping '{declaration.id}' uses unsupported polarity "
                f"'{polarity}'; Phase 4 supports only positive mappings"))
            continue
        target_name = target.strip()
        target_candidates = tuple(active_symbols_by_name.get(target_name, ()))
        if len(target_candidates) != 1:
            diagnostics.append(_source_diagnostic(
                declaration, "invalid_dialect_mapping",
                f"dialect mapping '{declaration.id}' target '{target_name}' "
                "must resolve to exactly one active symbol name",
                related_ids=tuple(sorted(item.id for item in target_candidates))))
            continue
        target_declaration = target_candidates[0]
        is_visible = visible(declaration, target_declaration)
        if workspace.linking_visibility != "legacy" and not is_visible:
            diagnostics.append(_visibility_diagnostic(
                workspace, declaration, target_declaration,
                f"dialect target '{target_name}'"))
        route_allowed = bool(
            declaration.status == "active"
            and declaration.status not in EXCLUDED_STATUSES
            and declaration.id not in superseded_ids
            and id_counts.get(declaration.id) == 1
            and not declaration.access_policy
            and not target_declaration.access_policy
            and (is_visible or workspace.linking_visibility != "strict")
        )
        if not route_allowed:
            continue
        for raw_phrase in phrases:
            phrase = raw_phrase.strip().lower()
            mapping_targets.setdefault(phrase, set()).add(target_name)
            mapping_sources.setdefault(phrase, []).append(declaration)

    for phrase in sorted(mapping_targets):
        mapped = set(mapping_targets[phrase])
        routing_targets = mapped | direct_routing.get(phrase, set())
        public_targets = mapped | direct_public.get(phrase, set())
        private_conflict = bool(
            direct_routing.get(phrase, set()) - direct_public.get(phrase, set()))
        if len(routing_targets) > 1:
            related = tuple(sorted(routing_targets))
            for declaration in sorted(
                mapping_sources[phrase], key=_declaration_sort_key):
                diagnostics.append(_source_diagnostic(
                    declaration, "ambiguous_dialect_mapping",
                    f"dialect phrase '{phrase}' maps to multiple active symbols: "
                    + ", ".join(related),
                    severity="warning", related_ids=related))
            if not private_conflict:
                dialect_targets[phrase] = tuple(sorted(public_targets))
            continue
        target_tuple = tuple(sorted(mapped))
        dialect_aliases[phrase] = target_tuple
        dialect_targets[phrase] = target_tuple

    return indexes


def _compile_diagnostics(
    *,
    declarations: Tuple[Declaration, ...],
    edges: Tuple[CompiledEdge, ...],
    revision_cycles: Mapping[frozenset, List[CompiledEdge]],
    authoritative_supersedes: Tuple[CompiledEdge, ...],
    diagnostics: List[CompilationDiagnostic],
) -> None:
    for declaration in declarations:
        raw_relations = declaration.fields.get("relations")
        if not isinstance(raw_relations, dict):
            continue
        for relation in sorted(set(raw_relations) - set(RELATION_REGISTRY)):
            diagnostics.append(_source_diagnostic(
                declaration, "unknown_relation",
                f"memory '{declaration.id}' uses unknown relation '{relation}'"))

    for edge in edges:
        if edge.status in {"resolved", "visibility_violation"}:
            continue
        related = ()
        target = f"relation '{edge.relation}' target '{edge.target_ref}'"
        if edge.status in {"ambiguous", "kind_mismatch"}:
            related = tuple(sorted(set(edge.candidate_ids)))
            candidates = ", ".join(related)
            if edge.status == "ambiguous":
                code = "ambiguous_relation_target"
                message = f"{target} is ambiguous" + (f": {candidates}" if candidates else "")
            else:
                code = "relation_target_kind_mismatch"
                message = f"{target} has the wrong type prefix; available target(s): {candidates}"
        else:
            code = "unresolved_symbol"
            message = f"relation '{edge.relation}' points to unknown declaration '{edge.target_ref}'"
        diagnostics.append(_source_diagnostic(edge, code, message, related_ids=related))

    for component, edges_in_cycle in revision_cycles.items():
        path = _canonical_cycle_path(component, edges_in_cycle)
        message = "revision relation cycle detected: " + " -> ".join(path)
        related = path[:-1]
        for edge in edges_in_cycle:
            diagnostics.append(_source_diagnostic(
                edge, "revision_cycle",
                message,
                related_ids=related))

    successors_by_target: Dict[str, Dict[str, CompiledEdge]] = {}
    for edge in authoritative_supersedes:
        if edge.target_id is None:
            continue
        successors_by_target.setdefault(edge.target_id, {}).setdefault(
            edge.source_id, edge)
    for target_id, successors in sorted(successors_by_target.items()):
        if len(successors) < 2:
            continue
        successor_ids = tuple(sorted(successors))
        for source_id in successor_ids:
            edge = successors[source_id]
            diagnostics.append(_source_diagnostic(
                edge, "supersedes_fork",
                f"'{target_id}' is superseded by multiple active declarations: "
                + ", ".join(successor_ids),
                severity="warning", related_ids=(target_id,) + successor_ids))


def _postorder(root, adjacency, visited):
    """Yield each reachable node once, after all unvisited descendants."""
    visited.add(root)
    stack = [(root, iter(adjacency.get(root, ())))]
    while stack:
        node, neighbors = stack[-1]
        for neighbor in neighbors:
            if neighbor not in visited:
                visited.add(neighbor)
                stack.append((neighbor, iter(adjacency.get(neighbor, ()))))
                break
        else:
            stack.pop()
            yield node


def _cyclic_components(
    edges: Tuple[CompiledEdge, ...],
) -> Tuple[frozenset, ...]:
    """Return deterministic strongly connected components that contain a cycle."""
    outgoing = defaultdict(set)
    incoming = defaultdict(set)
    for edge in edges:
        if edge.target_id is not None:
            outgoing[edge.source_id].add(edge.target_id)
            incoming[edge.target_id].add(edge.source_id)

    visited = set()
    finished = []
    for root in outgoing:
        if root not in visited:
            finished.extend(_postorder(root, outgoing, visited))

    visited.clear()
    components = []
    for root in reversed(finished):
        if root not in visited:
            component = frozenset(_postorder(root, incoming, visited))
            if len(component) > 1 or root in outgoing.get(root, ()):
                components.append(component)
    return tuple(sorted(components, key=lambda item: tuple(sorted(item))))


def _edges_by_cycle(edges: Tuple[CompiledEdge, ...]) -> Dict[frozenset, List[CompiledEdge]]:
    groups = {component: [] for component in _cyclic_components(edges)}
    owner = {node: component for component in groups for node in component}
    for edge in edges:
        component = owner.get(edge.source_id)
        if component is not None and edge.target_id in component:
            groups[component].append(edge)
    return groups


def _canonical_cycle_path(
    component: frozenset,
    edges: Sequence[CompiledEdge],
) -> Tuple[str, ...]:
    adjacency = defaultdict(set)
    for edge in edges:
        if edge.target_id is not None and edge.source_id in component and edge.target_id in component:
            adjacency[edge.source_id].add(edge.target_id)
    start = min(component)
    if start in adjacency[start]:
        return (start, start)

    # A finished vertex has no route to start except through a still-active
    # ancestor. Revisiting it cannot yield an earlier simple cycle.
    visited = {start}
    stack = [(start, iter(sorted(adjacency[start])))]
    while stack:
        _, neighbors = stack[-1]
        for neighbor in neighbors:
            if neighbor == start:
                return tuple(node for node, _ in stack) + (start,)
            if neighbor not in visited:
                visited.add(neighbor)
                stack.append((neighbor, iter(sorted(adjacency[neighbor]))))
                break
        else:
            stack.pop()
    # Strong connectivity guarantees a cycle through start.  This fallback is
    # defensive and deterministic if an inconsistent edge set reaches here.
    return tuple(sorted(component)) + (min(component),)


_SOURCE_WORKERS = 4
_SOURCE_PARALLEL_THRESHOLD = 128
_source_pool_gate = Lock()


def _source_mapper(scope):
    """Share workers only across phases of this read and join them before returning."""
    pool = None

    def map_files(operation, paths):
        nonlocal pool
        if pool is None:
            if not _source_pool_gate.acquire(blocking=False):
                return list(map(operation, paths))
            scope.callback(_source_pool_gate.release)
            try:
                from concurrent.futures import ThreadPoolExecutor
                pool = ThreadPoolExecutor(max_workers=_SOURCE_WORKERS)
            except (ImportError, RuntimeError):
                return list(map(operation, paths))
            scope.enter_context(pool)

        def batch(start):
            return list(map(operation, paths[start:start + width]))

        width = (len(paths) + _SOURCE_WORKERS - 1) // _SOURCE_WORKERS
        submitted = []
        try:
            for start in range(0, len(paths), width):
                submitted.append(pool.submit(batch, start))
        except RuntimeError:
            # Joining already started batches keeps retries from overlapping.
            from concurrent.futures import wait
            wait(submitted)
            return list(map(operation, paths))
        return [value for future in submitted for value in future.result()]

    return map_files


_final_path = getattr(os.path, "_getfinalpathname", None)


def _canonical_local_path(path):
    """Resolve again on every call. For an already canonical DOS path, the
    second namespace check in ntpath.realpath would reopen the same spelling.
    """
    if _final_path and type(path) is str and path[1:3] == ":\\":
        try:
            if _final_path(path) == "\\\\?\\" + path:
                return path
        except (OSError, ValueError):
            pass
    return os.path.realpath(path)


def source_state_signature(
    paths: Sequence[str],
    *,
    extra_schema_files: Sequence[str] = (),
    parallel_reads: bool = False,
) -> str:
    """Hash path, stat, and content state for safe in-process reloads.

    mtime and size remain useful invalidation hints, while the content digest
    detects same-size changes whose timestamp was restored.  File membership
    and root-relative labels detect additions, deletions, and renames.
    """
    with ExitStack() as scope:
        mapper = _source_mapper(scope) if parallel_reads else None
        return _read_source_signature(paths, extra_schema_files, mapper)


def _read_source_signature(paths, extra_schema_files, mapper):
    normalized = _normalized_paths(paths)
    bindings = SourceBindings()
    files = _source_input_files(normalized, extra_schema_files, bindings, mapper=mapper)
    roots = _roots_for_paths(normalized)

    def inspect_file(path, parallel=False):
        label = _fingerprint_label(path, roots)
        try:
            stat = os.stat(path)
            if parallel and not _stat.S_ISREG(stat.st_mode):
                return None
            # Parallel reads use bounded chunks directly on the regular file.
            with open(path, "rb", buffering=0 if parallel else -1) as handle:
                if not parallel:
                    digest = hashlib.sha256(handle.read())
                else:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: handle.read(131072), b""):
                        digest.update(chunk)
            return {
                "path": label,
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
                "sha256": digest.hexdigest(),
            }
        except OSError as exc:
            if parallel and exc.errno in (errno.EMFILE, errno.ENFILE):
                return None
            return {"path": label, "missing": True}

    ordered = sorted(files, key=_path_sort_key)
    if mapper is not None and len(ordered) >= _SOURCE_PARALLEL_THRESHOLD:
        entries = mapper(lambda path: inspect_file(path, parallel=True), ordered)
        # Recheck descriptor exhaustion and special files on the calling thread.
        for i, entry in enumerate(entries):
            if entry is None:
                entries[i] = inspect_file(ordered[i])
    else:
        entries = list(map(inspect_file, ordered))
    entries.extend(bindings.entries(normalized))
    return _digest_json({
        "compiler_contract": COMPILER_CONTRACT_VERSION,
        "entries": entries,
    })


def _compiled_fingerprint(workspace: Workspace, paths: Sequence[str]) -> str:
    compiler_contract = (
        EXPLICIT_EDGE_COMPILER_CONTRACT_VERSION
        if workspace.explicit_edges_enabled
        else COMPILER_CONTRACT_VERSION
    )
    if paths:
        # Reuse the existing audited content fingerprint, then bind it to the
        # compiler contract version.  Paths are normalized and sorted first so
        # caller input order cannot change the compiled identity.
        from memdsl.review import workspace_fingerprint

        source_digest = workspace_fingerprint(paths, workspace=workspace)
        payload = {
            "compiler_contract": compiler_contract,
            "workspace_fingerprint": source_digest,
        }
    else:
        payload = {
            "compiler_contract": compiler_contract,
            "workspace": _in_memory_workspace_payload(workspace),
        }
    payload["lexical_contract"] = LEXICAL_CONTRACT_VERSION
    return _digest_json(payload)


def _fingerprint_sources(sources, *, declarations: bool = False) -> list:
    records = []
    for source in sources:
        item = {
            "kind": source.kind,
            "name": source.name,
            "module": source.module,
            "file": str(source.file).replace("\\", "/"),
            "line": source.line,
            "fields": _json_safe(source.fields),
        }
        if declarations:
            item["uses"] = list(source.uses)
            item["module_statements"] = list(source.module_statements)
        records.append(item)
    return sorted(records, key=lambda item: (
        item["kind"] if declarations else "",
        item["name"], item["file"], item["line"],
        json.dumps(item["fields"], ensure_ascii=False, sort_keys=True),
    ))


def _fingerprint_descriptors(descriptors) -> list:
    records = []
    for descriptor in descriptors:
        item = descriptor.as_dict()
        item.pop("source", None)
        records.append(_json_safe(item))
    return sorted(records, key=lambda item: str(item.get("name", "")))


def _in_memory_workspace_payload(workspace: Workspace) -> dict:
    documents = []
    declaration_files = {str(item.file) for item in workspace.declarations}
    for document in workspace.documents:
        # Declaration-backed document semantics are already represented on
        # each declaration.  Retain only empty source documents here so a
        # module/use header awaiting an approved append still affects the
        # in-memory fingerprint without breaking reversed-declaration parity.
        if str(document.file) in declaration_files:
            continue
        documents.append({
            "file": str(document.file).replace("\\", "/"),
            "module": document.module,
            "module_statements": [
                {"value": item.value, "line": item.line}
                for item in document.module_statements
            ],
            "uses": [
                {"value": item.value, "line": item.line}
                for item in document.use_statements
            ],
        })
    documents.sort(key=lambda item: (
        item["file"],
        str(item["module"] or ""),
        json.dumps(item, ensure_ascii=False, sort_keys=True),
    ))
    payload = {
        "workspace_schema_version": workspace.schema_version,
        "linking_visibility": workspace.linking_visibility,
        "enforcement_mode": workspace.enforcement_mode,
        "declarations": _fingerprint_sources(workspace.declarations, declarations=True),
        "documents": documents,
        "types": _fingerprint_descriptors(workspace.registry.descriptors()),
    }
    if workspace.explicit_edges_enabled:
        payload.update({
            "explicit_edges_enabled": True,
            "explicit_edges": _fingerprint_sources(workspace.explicit_edges),
            "edge_events": _fingerprint_sources(workspace.edge_events),
            "edge_relations": _fingerprint_descriptors(workspace.registry.edge_relation_descriptors()),
        })
    return payload


def _source_input_files(
    paths: Sequence[str],
    extra_schema_files: Sequence[str],
    bindings=None,
    *,
    mapper=None,
) -> set:
    def resolve(path):
        target = _canonical_local_path(path)
        return bindings.record(path, target) if bindings is not None else target
    files = set()
    manifests = set()
    for path in paths:
        if os.path.isdir(path):
            for root, _dirs, names in source_directories(path, parallel_reads=mapper is not None):
                members = [os.path.join(root, name) for name in names if name.endswith(".mem")]
                if mapper is not None and len(members) >= _SOURCE_PARALLEL_THRESHOLD:
                    resolved = mapper(_canonical_local_path, members)
                    files.update(resolved)
                    if bindings is not None:
                        for member, target in zip(members, resolved):
                            bindings.record(member, target)
                else:
                    files.update(map(resolve, members))
            manifest = os.path.join(path, "memdsl.json")
        else:
            files.add(resolve(path))
            manifest = os.path.join(os.path.dirname(path), "memdsl.json")
        if os.path.isfile(manifest):
            files.add(resolve(manifest))
            manifests.add(manifest)

    for manifest in manifests:
        try:
            with open(manifest, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            continue
        schemas = payload.get("schemas", []) if isinstance(payload, dict) else []
        if isinstance(schemas, list):
            for schema in schemas:
                if isinstance(schema, str) and schema.strip():
                    files.add(resolve(os.path.abspath(os.path.join(
                        os.path.dirname(manifest), schema))))
    for schema in extra_schema_files:
        if str(schema).strip():
            files.add(resolve(str(schema)))
    return files


def _normalized_paths(paths: Iterable[Union[str, os.PathLike]]) -> Tuple[str, ...]:
    unique = {}
    for raw in paths:
        path = os.path.abspath(os.fspath(raw))
        unique.setdefault(os.path.normcase(path), path)
    return tuple(unique[key] for key in sorted(unique))


def _roots_for_paths(paths: Sequence[str]) -> Tuple[str, ...]:
    roots = {}
    for path in paths:
        root = _canonical_local_path(path if os.path.isdir(path) else os.path.dirname(path))
        roots[os.path.normcase(root)] = root
    return tuple(roots[key] for key in sorted(roots))


# Cache only the pure formatting of rooted absolute names. Resolve the path
# on every call, including the second lookup after discovery.
_label_for_resolved_path = lru_cache(maxsize=1024)(path_label)


def _fingerprint_label(path: str, roots: Sequence[str]) -> str:
    return _label_for_resolved_path(_canonical_local_path(path), tuple(roots))


def _freeze_index(index, order=None):
    """Freeze sorted keys, retaining insertion order for preordered posting lists."""
    return MappingProxyType({
        key: tuple(sorted(values, key=order) if order else values)
        for key, values in sorted(index.items())
    })


def _declaration_sort_key(declaration: Declaration) -> tuple:
    file_name = str(declaration.file)
    return (
        declaration.id,
        file_name.startswith("<"),
        os.path.normcase(file_name),
        declaration.line,
        _digest_json(_json_safe(declaration.fields)),
    )


def _edge_sort_key(edge: CompiledEdge) -> tuple:
    return (
        edge.source_id,
        os.path.normcase(str(edge.file)),
        edge.line,
        edge.relation,
        edge.target_id or edge.target_ref,
        edge.ordinal,
        edge.edge_id,
    )


def _compiled_explicit_edge_sort_key(edge: CompiledExplicitEdge) -> tuple:
    return (
        edge.source_id or edge.source_ref,
        edge.relation,
        edge.target_id or edge.target_ref,
        edge.edge_id,
    )


def _source_item_sort_key(item) -> tuple:
    return (
        os.path.normcase(str(item.file)),
        str(item.file),
        item.line,
        item.id,
        _digest_json(_json_safe(item.fields)),
    )


def _ordered_edge_events(events, valid_event_keys) -> Tuple[CompiledEdgeLifecycleEvent, ...]:
    ordered = sorted(events, key=lambda e: (
        e.event_at, e.event_id, os.path.normcase(str(e.file)), str(e.file), e.line))
    # Zone-less timestamps have no absolute instant. Preserve their positions
    # in the legacy text order, then order comparable events by absolute time.
    # Invalid events retain their diagnostic positions and cannot reorder
    # a valid transition against a zone-less transition.
    positions = []
    timed = []
    for index, event in enumerate(ordered):
        if (event.file, event.line, event.event_id) in valid_event_keys:
            instant = _dt.datetime.fromisoformat(event.event_at.replace("Z", "+00:00"))
            if instant.tzinfo is not None:
                positions.append(index)
                timed.append((instant, event))
    timed.sort(key=lambda pair: (pair[0], pair[1].event_id))
    for index, (_, event) in zip(positions, timed):
        ordered[index] = event
    return tuple(ordered)


def _use_sort_key(use: UseResolution) -> tuple:
    return (
        os.path.normcase(str(use.file)),
        str(use.file),
        use.line,
        use.target,
        use.status,
        use.target_kind,
    )


def _diagnostic_sort_key(diagnostic: CompilationDiagnostic) -> tuple:
    return (
        os.path.normcase(str(diagnostic.file)),
        str(diagnostic.file),
        diagnostic.line,
        diagnostic.code,
        diagnostic.decl_id or "",
        diagnostic.message,
    )


def _edge_id(
    source: Declaration,
    relation: str,
    target_ref: str,
    ordinal: int,
    source_occurrence: int,
) -> str:
    digest = _digest_json({
        "source_id": source.id,
        "file": str(source.file).replace("\\", "/"),
        "line": source.line,
        "relation": relation,
        "target_ref": target_ref,
        "ordinal": ordinal,
        "source_occurrence": source_occurrence,
    })
    return f"edge:{digest[:24]}"


def _path_sort_key(path: str) -> tuple:
    return os.path.normcase(path), path


def _json_safe(value):
    if isinstance(value, dict):
        return {
            str(key): _json_safe(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)
