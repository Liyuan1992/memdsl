"""Deterministic report, quarantine, and strict resolved views.

Phase 5 keeps legacy/report serving behavior intact and enables enforcement
only for ``memdsl.workspace.v2``/``v3`` workspaces that explicitly opt in. Source is
still authoritative; this module classifies declarations for one read context
without editing source or closing the lint/review repair lane.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import os
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import chain
from types import MappingProxyType
from typing import FrozenSet, Mapping, Optional, Sequence, Tuple

from memdsl._wire import _diagnostic_values, digest_json
from memdsl.authority import _is_current, authoritative_superseded_ids
from memdsl.compiler import (
    CompilationDiagnostic,
    CompiledWorkspace,
    WorkspaceInput,
    _cyclic_components,
    _supersession_walk,
    ensure_compiled,
)
from memdsl.model import Declaration, EXCLUDED_STATUSES
from memdsl.schema import _parse_date


VIEW_CONTRACT_VERSION = "memdsl.resolved_view.phase5.v1"
RESOLVED_VIEW_SCHEMA = "memdsl.resolved_view.v1"


@dataclass(frozen=True)
class DiagnosticEnforcement:
    """Pollution scope applied by quarantine and strict modes."""

    quarantine: str = "report"
    strict: str = "report"

    def for_mode(self, mode: str) -> str:
        return self.strict if mode == "strict" else self.quarantine


def _same_enforcement(scope, *codes):
    return {code: DiagnosticEnforcement(scope, scope) for code in codes}


# Stable Phase 5 enforcement table.  ``declaration`` isolates the diagnostic
# owner, ``file`` isolates declarations whose lexical module/use context is
# uncertain, ``family_sources`` isolates fork successors, ``family`` isolates
# every explicit revision-family participant, and ``workspace`` fails closed.
ENFORCEMENT_TABLE = MappingProxyType({
    "duplicate_declaration_id": DiagnosticEnforcement("workspace", "workspace"),
    "revision_cycle": DiagnosticEnforcement("family", "family"),
    "supersedes_fork": DiagnosticEnforcement("family_sources", "family"),
    **_same_enforcement(
        "file", "ambiguous_use_target", "unresolved_use_target", "unsupported_use_wildcard",
        "multiple_module_statements",
    ),
    **_same_enforcement(
        "declaration", "visibility_violation", "unresolved_symbol", "ambiguous_relation_target",
        "relation_target_kind_mismatch", "unknown_relation", "invalid_dialect_mapping",
        "unsupported_dialect_polarity", "ambiguous_dialect_mapping", "unknown_memory_type",
        "missing_evidence", "missing_required_field", "unknown_type_field", "unsupported_type_capability",
        "invalid_guard", "invalid_guard_regex", "unknown_guard_field", "invalid_access_policy",
        "unknown_access_policy_field", "invalid_lifecycle_date",
        "invalid_lifecycle", "invalid_lifecycle_status", "conflicting_lifecycle_field",
        "unknown_lifecycle_field", "invalid_evidence",
    ),
})


@dataclass(frozen=True)
class ViewDiagnostic:
    """A compiler/lint diagnostic annotated with its Phase 5 policy."""

    code: str
    severity: str
    message: str
    file: str
    line: int
    decl_id: Optional[str] = None
    related_ids: Tuple[str, ...] = ()
    enforcement_scope: str = "report"


@dataclass(frozen=True)
class ViewContext:
    """Inputs that identify one deterministic checkout."""

    source_fingerprint: str
    as_of: _dt.date
    principal: Optional[str] = None
    granted_scopes: FrozenSet[str] = field(default_factory=frozenset)
    policy_version: str = ""
    compatibility_mode: str = "v0.6"
    enforcement_mode: str = "report"
    principal_trusted: bool = False
    principal_roles: FrozenSet[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class ResolvedView:
    """One classified read view over a compiled workspace."""

    view_id: str
    context: ViewContext
    authoritative: Tuple[Declaration, ...]
    provisional: Tuple[Declaration, ...]
    quarantined: Tuple[Declaration, ...]
    excluded: Tuple[Declaration, ...]
    diagnostics: Tuple[ViewDiagnostic, ...]
    status: str = "ok"
    blocking_diagnostics: Tuple[ViewDiagnostic, ...] = ()
    quarantine_reasons: Mapping[int, Tuple[str, ...]] = field(
        default_factory=dict, repr=False, compare=False)
    excluded_reasons: Mapping[int, Tuple[str, ...]] = field(
        default_factory=dict, repr=False, compare=False)
    unauthorized: Tuple[Declaration, ...] = field(
        default=(), repr=False, compare=False)
    compiled: Optional[CompiledWorkspace] = field(
        default=None, repr=False, compare=False)
    _owned_snapshot: bool = field(default=False, repr=False, compare=False)

    @property
    def enforcement_active(self) -> bool:
        return self.context.enforcement_mode in {"quarantine", "strict"}

    @property
    def blocked(self) -> bool:
        return self.status == "compiler_error"

    def diagnostic_summary(self) -> dict:
        return diagnostic_summary(self.diagnostics)

    def metadata(self) -> dict:
        metadata = {
            "view_id": self.view_id,
            "source_fingerprint": self.context.source_fingerprint,
            "as_of": self.context.as_of.isoformat(),
            "compatibility_mode": self.context.compatibility_mode,
            "enforcement_mode": self.context.enforcement_mode,
        }
        if self.enforcement_active:
            metadata.update({
                "schema_version": RESOLVED_VIEW_SCHEMA,
                "status": self.status,
            })
        return metadata

    @cached_property
    def _lane_by_object(self):
        return MappingProxyType({
            id(item): lane
            for lane in ("quarantined", "provisional", "authoritative")
            for item in getattr(self, lane)
        })

    def lane_for(self, declaration: Declaration) -> str:
        return self._lane_by_object.get(id(declaration), "excluded")

    def inactive_dependencies(self, full_id: str) -> Tuple[str, ...]:
        """Readable inactive premises reached via current depends_on chains."""
        return self._dependency_review(full_id)[0]

    def _dependency_review(self, full_id: str) -> Tuple[Tuple[str, ...], bool]:
        """Stop at the first unavailable premise on each path and visit cycles once.

        Only the enforcement check needs to know whether a dependency could
        not be inspected. Never return identities behind a read boundary.
        """
        compiled = self.compiled
        if compiled is None:
            return (), False
        root = compiled.resolved_by_id.get(full_id)
        if (root is None or self.lane_for(root) != "authoritative"
                or not _readable(root, self.context)):
            return (), False
        pending = [full_id]
        seen = {full_id}
        inactive = set()
        incomplete = False
        while pending:
            for edge in compiled.outgoing.get(pending.pop(), ()):
                if edge.relation != "depends_on":
                    continue
                key = edge.target_id
                if edge.status != "resolved" or key is None:
                    incomplete = True
                    continue
                if key in seen:
                    continue
                seen.add(key)
                item = compiled.resolved_by_id.get(key)
                if item is None or item.status == "candidate" or not _readable(item, self.context):
                    incomplete = True
                elif self.lane_for(item) == "authoritative":
                    pending.append(key)
                else:
                    inactive.add(key)
        return tuple(sorted(inactive)), incomplete

    @cached_property
    def _searchable(self):
        return tuple(item for item in self.compiled.searchable_declarations
                     if self.lane_for(item) in {"authoritative", "provisional"})

    def _live_constraints(self):
        return (item for item in chain(self.authoritative, self.provisional)
                if item.runtime_role == "constraint" and item.status == "active")

    @cached_property
    def _snapshot_constraints(self):
        return tuple(self._live_constraints())

    @cached_property
    def _snapshot_suggestion_vocabulary(self):
        from memdsl.query import _suggestion_vocabulary
        return _suggestion_vocabulary(self, self.enforcement_active)

    @cached_property
    def _snapshot_aliases(self):
        from memdsl.query import _active_alias_map
        return _active_alias_map(self.compiled, self, self.enforcement_active)

    def reasons_for(self, declaration: Declaration) -> Tuple[str, ...]:
        return (
            self.quarantine_reasons.get(id(declaration))
            or self.excluded_reasons.get(id(declaration))
            or ()
        )

    def _expiry_gaps(self):
        """Active source records for which no effective revision remains."""
        for item in self.excluded:
            reasons = self.excluded_reasons.get(id(item), ())
            if (reasons == ("expired",) or "successor_expired" in reasons) and item.status == "active":
                yield item

    def public_counts(self) -> dict:
        unauthorized = {id(item) for item in self.unauthorized}
        return {
            "authoritative": len(self.authoritative),
            "provisional": len(self.provisional),
            "quarantined": len(self.quarantined),
            "excluded": sum(
                1 for item in self.excluded if id(item) not in unauthorized),
            "served": len(self.authoritative) + len(self.provisional),
        }

    def _quarantine_preview(self, items, field="quarantined"):
        return {
            field: [{"id": item.id, "reasons": list(self.reasons_for(item))} for item in items[:20]],
            field + "_truncated": len(items) > 20,
        }

    def envelope(
        self,
        *,
        include_diagnostics: bool = True,
        include_quarantined: bool = True,
    ) -> dict:
        """Return the access-filtered Phase 5 view envelope."""
        visible_diagnostics = self.visible_diagnostics()
        visible_blocking = tuple(
            item for item in self.blocking_diagnostics
            if item in visible_diagnostics)
        payload = {
            "schema_version": RESOLVED_VIEW_SCHEMA,
            "status": self.status,
            "view": self.metadata(),
            "counts": self.public_counts(),
            "diagnostic_summary": _enforcement_summary(
                visible_diagnostics, visible_blocking),
        }
        if include_diagnostics:
            payload["diagnostics"] = [
                _diagnostic_dict(item, self) for item in visible_diagnostics]
        if include_quarantined:
            payload["quarantined"] = [
                {
                    "id": item.id,
                    "reasons": list(self.quarantine_reasons.get(id(item), ())),
                }
                for item in self.quarantined
            ]
        return payload

    def visible_diagnostics(self) -> Tuple[ViewDiagnostic, ...]:
        """Hide diagnostics whose source is entirely unauthorized."""
        unauthorized = {id(item) for item in self.unauthorized}
        if self.compiled is None:
            return self.diagnostics
        visible = self.diagnostics
        if unauthorized:
            private_files = {item.file for item in self.compiled.declarations if id(item) in unauthorized}
            private_files.difference_update(item.file for item in self.compiled.declarations if id(item) not in unauthorized)

            def is_visible(diagnostic):
                owned = self.compiled.occurrences_by_id.get(diagnostic.decl_id) if diagnostic.decl_id else None
                if owned:
                    return any(id(item) not in unauthorized for item in owned)
                return diagnostic.file not in private_files

            visible = tuple(filter(is_visible, visible))
        if self.compiled.workspace.explicit_edges_enabled:
            readable = _readable_explicit_diagnostic_ids(self)
            visible = (item for item in visible if
                       not str(item.decl_id or "").startswith(("relation_edge:", "relation_edge_event:"))
                       or str(item.decl_id) in readable)
        return tuple(visible)


def _validate_scope(scope: Optional[str]) -> Optional[str]:
    """Scopes are opaque identifiers. Reject malformed routing before reading or checking."""
    if scope is not None and (not isinstance(scope, str) or not scope or scope.strip() != scope):
        raise ValueError("scope must be a non-empty string without surrounding whitespace")
    return scope


def _bound_source_view(source):
    """Return the compiled workspace and the view that supplies its read context."""
    if isinstance(source, ResolvedView):
        if source.compiled is None:
            raise ValueError("ResolvedView is not bound to a compiled workspace")
        return source.compiled, source
    compiled = ensure_compiled(source)
    return compiled, resolve_view(compiled)


def _default_context(compiled: CompiledWorkspace) -> ViewContext:
    mode = compiled.enforcement_mode
    compatibility = "v0.6"
    if mode in {"quarantine", "strict"}:
        compatibility = compiled.workspace_schema_version
        if compatibility == "memdsl.workspace.v2":
            compatibility = "workspace.v2"
    else:
        mode = "report"
    return ViewContext(
        source_fingerprint=compiled.source_fingerprint,
        as_of=_dt.date.today(),
        compatibility_mode=compatibility,
        enforcement_mode=mode,
    )


def resolve_view(
    source: WorkspaceInput,
    context: Optional[ViewContext] = None,
) -> ResolvedView:
    """Resolve a report-compatible or explicitly enforced workspace view."""
    compiled = ensure_compiled(source)
    context = context or _default_context(compiled)
    if context.source_fingerprint != compiled.source_fingerprint:
        raise ValueError("ViewContext source_fingerprint does not match workspace")
    if context.enforcement_mode not in {"report", "quarantine", "strict"}:
        raise ValueError(
            "enforcement_mode must be 'report', 'quarantine', or 'strict'")
    if (
        context.enforcement_mode in {"quarantine", "strict"}
        and compiled.workspace_schema_version not in {
            "memdsl.workspace.v2", "memdsl.workspace.v3"}
    ):
        raise ValueError(
            "quarantine/strict enforcement requires memdsl.workspace.v2 or v3")

    if context.enforcement_mode == "report":
        return _report_view(compiled, context)
    return _enforced_view(compiled, context)


def diagnostic_summary(diagnostics: Sequence[object]) -> dict:
    codes = {}
    errors = 0
    warnings = 0
    for diagnostic in diagnostics:
        code = str(getattr(diagnostic, "code", ""))
        severity = str(getattr(diagnostic, "severity", ""))
        codes[code] = codes.get(code, 0) + 1
        if severity == "error":
            errors += 1
        elif severity == "warning":
            warnings += 1
    return {
        "total": len(diagnostics),
        "errors": errors,
        "warnings": warnings,
        "codes": dict(sorted(codes.items())),
    }


def _report_view(compiled: CompiledWorkspace, context: ViewContext) -> ResolvedView:
    superseded = authoritative_superseded_ids(compiled)
    authoritative, provisional, excluded = [], [], []
    for declaration in compiled.declarations:
        status = declaration.status
        if not _is_current(declaration, status, superseded):
            excluded.append(declaration)
        elif status == "active":
            authoritative.append(declaration)
        else:
            provisional.append(declaration)
    diagnostics = (
        _all_diagnostics(compiled, context)
        if compiled.workspace.explicit_edges_enabled else
        tuple(_compiler_diagnostic(item) for item in compiled.diagnostics)
    )
    if not compiled.workspace.explicit_edges_enabled and "invalid" in compiled.by_status:
        # Report mode normally avoids a full lint pass. Surface why malformed
        # declarations were excluded without changing healthy v1 diagnostics.
        diagnostics += tuple(
            ViewDiagnostic(code, "error", f"memory '{d.id}' {message}", d.file, d.line, d.id)
            for d in compiled.by_status["invalid"]
            for code, message in d._structured_issues()
        )
    return ResolvedView(
        view_id=_view_id(context),
        context=context,
        authoritative=tuple(authoritative),
        provisional=tuple(provisional),
        quarantined=(),
        excluded=tuple(excluded),
        diagnostics=diagnostics,
        compiled=compiled,
    )


def _enforced_view(
    compiled: CompiledWorkspace,
    context: ViewContext,
) -> ResolvedView:
    diagnostics = _all_diagnostics(compiled, context)
    unauthorized = tuple(
        item for item in compiled.declarations if not _readable(item, context))
    unauthorized_objects = {id(item) for item in unauthorized}
    diagnostics = _revision_enforcement(compiled, context, diagnostics, unauthorized_objects)
    quarantined_objects, reasons, blocking = _quarantine_objects(
        compiled, diagnostics, context.enforcement_mode)

    ordered = sorted(compiled.declarations, key=_declaration_sort_key)
    authoritative, provisional, quarantined, excluded = [], [], [], []
    excluded_reasons = {}
    if blocking:
        excluded_reasons = {id(item): ("unauthorized",) for item in unauthorized}
        excluded.extend(unauthorized)
        quarantined = [item for item in ordered if id(item) not in unauthorized_objects]
        codes = {item.code for item in blocking}
        reasons = {id(item): codes.union(reasons.get(id(item), ())) for item in quarantined}
    else:
        unavailable = quarantined_objects | unauthorized_objects
        superseded = {
            edge.target_id for edge in compiled.authoritative_supersedes
            if edge.target_id is not None
            and (source := compiled.resolved_by_id.get(edge.source_id)) is not None
            and id(source) not in unavailable
        }
        for item in ordered:
            key = id(item)
            if key in unauthorized_objects:
                excluded.append(item)
                excluded_reasons[key] = ("unauthorized",)
            elif key in quarantined_objects:
                quarantined.append(item)
            else:
                reason = _exclusion_reason(item, context, superseded)
                if reason:
                    excluded.append(item)
                    excluded_reasons[key] = (reason,)
                elif item.status == "active":
                    authoritative.append(item)
                else:
                    provisional.append(item)
        if superseded and ("expired",) in excluded_reasons.values():
            _mark_expired_revisions(
                compiled, unavailable, authoritative, excluded, excluded_reasons)

    return ResolvedView(
        view_id=_view_id(context), context=context, compiled=compiled, diagnostics=diagnostics,
        authoritative=tuple(authoritative), provisional=tuple(provisional),
        quarantined=tuple(quarantined), excluded=tuple(excluded), unauthorized=unauthorized,
        status="compiler_error" if blocking else "ok", blocking_diagnostics=blocking,
        quarantine_reasons=MappingProxyType({key: tuple(sorted(value)) for key, value in reasons.items()}),
        excluded_reasons=MappingProxyType(excluded_reasons),
    )


def _mark_expired_revisions(compiled, unavailable, authoritative, excluded, reasons):
    """Keep corrections append-only even if their final replacement expired.

    A live revision can cover an older record through an expired intermediate.
    Mark only the chains without a live tip for review. Unreadable or isolated
    revisions have no authority, including in this backwards walk.
    """
    predecessors = {}
    for edge in compiled.authoritative_supersedes:
        source = compiled.resolved_by_id.get(edge.source_id)
        if source is not None and id(source) not in unavailable and edge.target_id is not None:
            predecessors.setdefault(edge.source_id, []).append(edge.target_id)
    covered = set()
    pending = [item.id for item in authoritative if item.id in predecessors]
    while pending:
        for prior in predecessors.get(pending.pop(), ()):
            if prior not in covered:
                covered.add(prior)
                pending.append(prior)
    for item in excluded:
        key = id(item)
        if reasons[key] == ("superseded",) and item.id not in covered and item.status == "active":
            reasons[key] = ("superseded", "successor_expired")
        elif reasons[key] == ("expired",) and item.id in covered:
            reasons[key] = ("expired", "superseded")


def _exclusion_reason(item, context, superseded):
    if item.status in EXCLUDED_STATUSES:
        return "lifecycle:" + item.status
    if _expired(item, context.as_of):
        return "expired"
    if item.id in superseded:
        return "superseded"
    return None


def _all_diagnostics(
    compiled: CompiledWorkspace,
    context: ViewContext,
) -> Tuple[ViewDiagnostic, ...]:
    # Import lazily so the linter can continue to depend on compiler without a
    # module initialization cycle.
    from memdsl.linter import lint

    compiler_by_key = {
        _diagnostic_key(item): item for item in compiled.diagnostics}
    seen = set()
    result = []
    for item in lint(compiled, today=context.as_of):
        key = _diagnostic_key(item)
        if key in seen:
            continue
        seen.add(key)
        compiler_item = compiler_by_key.get(key)
        related_ids = (
            compiler_item.related_ids if compiler_item is not None else ())
        policy = _policy_for(item.code, item.severity, item.decl_id)
        result.append(ViewDiagnostic(
            *_diagnostic_values(item),
            related_ids=related_ids,
            enforcement_scope=policy.for_mode(context.enforcement_mode),
        ))
    return tuple(sorted(result, key=_view_diagnostic_sort_key))


def _revision_enforcement(compiled, context, diagnostics, unauthorized):
    """Keep full-graph lint, but enforce only live cycles and unresolved forks."""
    if compiled.revision_cycle_edge_ids:
        active_edges = tuple(
            edge for source, edges in compiled.outgoing.items()
            if source in compiled.resolved_by_id
            and compiled.resolved_by_id[source].status == "active"
            for edge in edges if edge.edge_id in compiled.revision_cycle_edge_ids
        )
        active_cycles = set().union(*_cyclic_components(active_edges))
        # A candidate may close a structural loop, but must not quarantine
        # an active declaration. Active subcycles still need isolation.
        diagnostics = tuple(
            replace(d, enforcement_scope=(
                "declaration" if d.decl_id in active_cycles else "report"))
            if d.code == "revision_cycle" else d for d in diagnostics
        )
    forks = {d.related_ids[0] for d in diagnostics
             if d.code == "supersedes_fork" and d.related_ids}
    if not forks:
        return diagnostics

    # A join cannot certify itself if some *other* diagnostic invalidates a
    # participant. An unseen or expired successor must not pick a winner.
    isolated, _, blocking = _quarantine_objects(
        compiled, tuple(d for d in diagnostics if d.code != "supersedes_fork"),
        context.enforcement_mode)
    unavailable = isolated | unauthorized
    if blocking:
        return diagnostics
    closed = set()
    elapsed = set()
    for target in forks:
        leaves = 0
        expired_leaf = False
        for key, children in _supersession_walk(compiled, target):
            item = compiled.resolved_by_id[key]
            if id(item) in unavailable:
                break
            if _expired(item, context.as_of):
                # A direct, terminal alternative that has elapsed no longer
                # competes with its siblings. An expired join or an expired
                # intermediate must never certify convergence of live paths.
                parents = {edge.target_id for edge in compiled.outgoing.get(key, ())
                           if edge.relation == "supersedes" and edge.status == "resolved"}
                if children or parents != {target}:
                    break
                expired_leaf = True
                continue
            leaves += int(not children)
        else:
            if expired_leaf and leaves <= 1:
                elapsed.add(target)
            elif leaves == 1:
                closed.add(target)

    def classify(diagnostic):
        if diagnostic.code != "supersedes_fork" or not diagnostic.related_ids:
            return diagnostic
        target = diagnostic.related_ids[0]
        if target in elapsed:
            return replace(diagnostic, code="expired_supersedes_fork", severity="info",
                           enforcement_scope="report",
                           message="At most one revision remains after direct alternatives expired.")
        if target in closed:
            return replace(diagnostic, code="resolved_supersedes_fork", severity="info",
                           enforcement_scope="report",
                           message="All active revision paths converge on a single successor.")
        return diagnostic

    return tuple(map(classify, diagnostics))


def _quarantine_objects(
    compiled: CompiledWorkspace,
    diagnostics: Tuple[ViewDiagnostic, ...],
    mode: str,
) -> Tuple[set, dict, Tuple[ViewDiagnostic, ...]]:
    quarantined = set()
    reasons = {}
    blocking = []
    for diagnostic in diagnostics:
        scope = diagnostic.enforcement_scope
        if scope == "report":
            continue
        if scope == "workspace":
            blocking.append(diagnostic)
            continue
        declarations = []
        if scope in ("declaration", "family_sources"):
            declarations.extend(
                compiled.occurrences_by_id.get(diagnostic.decl_id or "", ()))
        elif scope == "file":
            declarations.extend(
                item for item in compiled.declarations
                if item.file == diagnostic.file)
        elif scope == "family":
            family_ids = set(diagnostic.related_ids)
            if diagnostic.decl_id:
                family_ids.add(diagnostic.decl_id)
            for declaration_id in sorted(family_ids):
                declarations.extend(
                    compiled.occurrences_by_id.get(declaration_id, ()))
        for declaration in declarations:
            object_id = id(declaration)
            quarantined.add(object_id)
            reasons.setdefault(object_id, set()).add(diagnostic.code)
    return quarantined, reasons, tuple(blocking)


def _policy_for(
    code: str,
    severity: str,
    decl_id: Optional[str],
) -> DiagnosticEnforcement:
    policy = ENFORCEMENT_TABLE.get(code)
    if policy is not None:
        return policy
    if severity == "error":
        fallback = "declaration" if decl_id else "file"
        return DiagnosticEnforcement(fallback, fallback)
    return DiagnosticEnforcement()


def _readable(declaration: Declaration, context: ViewContext) -> bool:
    raw = None
    if "access_policy" in declaration.fields:
        raw = declaration.fields.get("access_policy")
    elif "access" in declaration.fields:
        raw = declaration.fields.get("access")
    return access_policy_readable(raw, context)


def access_policy_readable(raw, context: ViewContext) -> bool:
    """Evaluate one record-level access policy without exposing object identity."""
    if raw is None or raw == {}:
        return True
    if not isinstance(raw, Mapping):
        return False
    readers = raw.get("readers")
    if not context.principal_trusted or not context.principal:
        return False
    if not isinstance(readers, list) or any(
            not isinstance(item, str) for item in readers):
        return False
    allowed = {item.strip() for item in readers if item.strip()}
    identities = {context.principal} | set(context.principal_roles)
    return "*" in allowed or bool(allowed & identities)


def _readable_explicit_diagnostic_ids(view: ResolvedView) -> set:
    """Return Edge/event ids whose record and resolved endpoints are readable."""
    compiled = view.compiled
    if compiled is None:
        return set()
    readable = set()
    for edge in compiled.explicit_edges:
        if not access_policy_readable(edge.access_policy, view.context):
            continue
        endpoints = (compiled.resolved_by_id.get(key) for key in (edge.source_id, edge.target_id)
                     if key is not None)
        candidates = (item for key in edge.candidate_ids for item in compiled.occurrences_by_id.get(key, ()))
        if any(item is not None and not _readable(item, view.context) for item in endpoints):
            continue
        if any(not _readable(item, view.context) for item in candidates):
            continue
        readable.add(edge.edge_id)
        readable.update(
            event.event_id
            for event in compiled.edge_events_by_edge.get(edge.edge_id, ()))
    return readable


def _expired(declaration: Declaration, as_of: _dt.date) -> bool:
    value = _parse_date(declaration._lifecycle_field("valid_until"))
    return value is not None and value < as_of


def _compiler_diagnostic(item: CompilationDiagnostic) -> ViewDiagnostic:
    return ViewDiagnostic(
        *_diagnostic_values(item),
        related_ids=item.related_ids,
    )


def _diagnostic_key(item: object) -> tuple:
    return (
        getattr(item, "code", ""),
        getattr(item, "severity", ""),
        getattr(item, "message", ""),
        getattr(item, "file", ""),
        getattr(item, "line", 0),
        getattr(item, "decl_id", None),
    )


def _view_diagnostic_sort_key(item: ViewDiagnostic) -> tuple:
    return (
        item.file,
        item.line,
        item.code,
        item.decl_id or "",
        item.message,
        item.related_ids,
    )


def _declaration_sort_key(item: Declaration) -> tuple:
    return (item.id, item.file, item.line)


def _diagnostic_dict(item: ViewDiagnostic, view: ResolvedView) -> dict:
    unauthorized_ids = {declaration.id for declaration in view.unauthorized}
    restricted_related = bool(set(item.related_ids) & unauthorized_ids)
    return {
        "code": item.code,
        "severity": item.severity,
        "scope": item.enforcement_scope,
        "message": (
            "diagnostic details withheld by access policy"
            if restricted_related else item.message),
        "file": os.path.basename(item.file) if item.file else item.file,
        "line": item.line,
        "decl_id": item.decl_id,
        "related_ids": (
            [] if restricted_related else list(item.related_ids)),
    }


def _enforcement_summary(
    diagnostics: Sequence[ViewDiagnostic],
    blocking: Sequence[ViewDiagnostic],
) -> dict:
    summary = diagnostic_summary(diagnostics)
    summary.update({
        "blocking": len(blocking),
        "enforced": sum(
            1 for item in diagnostics if item.enforcement_scope != "report"),
    })
    return summary


def _view_id(context: ViewContext) -> str:
    principal_digest = (
        hashlib.sha256(context.principal.encode("utf-8")).hexdigest()
        if context.principal_trusted and context.principal is not None
        else "anonymous"
    )
    payload = {
        "view_contract": VIEW_CONTRACT_VERSION,
        "source_fingerprint": context.source_fingerprint,
        "as_of": context.as_of.isoformat(),
        "principal": principal_digest,
        "principal_trusted": context.principal_trusted,
        "principal_roles": (
            sorted(context.principal_roles) if context.principal_trusted else []),
        "granted_scopes": sorted(context.granted_scopes),
        "policy_version": context.policy_version,
        "compatibility_mode": context.compatibility_mode,
        "enforcement_mode": context.enforcement_mode,
    }
    return digest_json(payload)
