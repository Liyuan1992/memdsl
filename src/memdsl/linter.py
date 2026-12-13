"""Linter: code-style diagnostics for memory source.

Implements the v0.5 schema-driven rule set from the spec:

    unresolved_symbol           error    subject/relation target not defined
    ambiguous_relation_target  error    relation target resolves to many occurrences
    relation_target_kind_mismatch error full id uses the wrong type prefix
    unknown_relation           error    nested relation key is not registered
    revision_cycle             error    supersedes/revision_of cycle
    supersedes_fork            warning  multiple active successors share a target
    unresolved_use_target      warning/error exact use target is missing
    ambiguous_use_target       warning/error module/symbol use collision
    unsupported_use_wildcard   warning/error Phase 4 use is exact-only
    visibility_violation       warning/error reference is outside local/use visibility
    multiple_module_statements warning/error workspace v2 allows one module per file
    invalid_dialect_mapping    error    dialect target/phrases are structurally invalid
    ambiguous_dialect_mapping  warning  phrase maps to multiple active symbols
    unsupported_dialect_polarity error  negative mapping precedence is not frozen
    ambiguous_alias             warning  alias resolves to multiple symbols
    duplicate_declaration_id    error    same id declared twice
    duplicate_declaration       warning  same type+subject+scope+claim
    missing_evidence            error    active long-term declaration without evidence
    invalid_evidence            error    evidence is malformed
    invalid_lifecycle           error    lifecycle is not a nested block
    invalid_lifecycle_status    error    unknown or non-scalar status
    unknown_lifecycle_field     error    unknown nested lifecycle field
    conflicting_lifecycle_field error    flat and nested values disagree
    invalid_lifecycle_date      error    invalid date or inverted validity range
    unknown_memory_type         error    no loaded schema defines this type
    missing_required_field      error    type schema requires a missing field
    unknown_type_field          error    strict type schema does not allow a field
    type_force_mismatch         warning  force is outside the type schema policy
    stale_memory                warning  expired declaration or old temporal memory
    module_too_large            warning  module exceeds declaration budget
    invalid_guard               error    guard is not a nested block
    invalid_guard_regex         error    guard contains an invalid regex
    unknown_guard_field         warning  guard field is not defined
    guard_without_rule          warning  guard has no deny/require condition
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from typing import List, Optional

from memdsl.compiler import WorkspaceInput, ensure_compiled
from memdsl._wire import _diagnostic_fields, _diagnostic_values
from memdsl.model import (
    EDGE_LIFECYCLE_ACTIONS, Declaration, ReviewableSource, _EDGE_STATUSES,
    _edge_issues, _event_issues,
)
from memdsl.schema import _parse_date

STALE_STATE_DAYS = 180
MODULE_MAX_DECLARATIONS = 50

_GUARD_FIELDS = {
    "when_any", "deny_any", "deny_regex", "require_any", "require_regex",
}


@dataclass
class Diagnostic:
    code: str
    severity: str  # 'error' | 'warning'
    message: str
    file: str
    line: int
    decl_id: Optional[str] = None

    def as_dict(self) -> dict:
        return _diagnostic_fields(self)

    def render(self) -> str:
        return f"{self.file}:{self.line}: {self.severity}[{self.code}] {self.message}"


def _present(d: Declaration, field_name: str) -> bool:
    if field_name == "lifecycle":
        return bool(d.lifecycle)
    if field_name == "access_policy":
        return bool(d.access_policy)
    value = d.field(field_name)
    return value not in (None, "", [], {})


def _code(d: Declaration, capability: str, default: str) -> str:
    if d.type_descriptor is None:
        return default
    return str(d.type_descriptor.diagnostic_codes.get(capability, default))


def lint(ws: WorkspaceInput, today: Optional[_dt.date] = None) -> List[Diagnostic]:
    today = today or _dt.date.today()
    compiled = ensure_compiled(ws)
    ws = compiled.workspace
    diags: List[Diagnostic] = []
    known = ws.known_names() | ws.known_symbols()

    def error(item: ReviewableSource, code: str, message: str) -> None:
        diags.append(Diagnostic(code, "error", message, item.file, item.line, item.id))

    def warn(item: ReviewableSource, code: str, message: str) -> None:
        diags.append(Diagnostic(code, "warning", message, item.file, item.line, item.id))

    # duplicate content (same type+subject+scope+claim)
    seen_content = {}
    for d in ws.declarations:
        claim = d.claim_text.strip().lower()
        if not claim:
            continue
        key = (d.kind, d.subject, d.scope, claim)
        if key in seen_content and seen_content[key].id != d.id:
            warn(d, "duplicate_declaration",
                 f"'{d.id}' duplicates '{seen_content[key].id}' "
                 f"(same type/subject/scope/claim)")
        else:
            seen_content.setdefault(key, d)

    # ambiguous aliases
    for alias, symbols in ws.alias_map().items():
        if len(set(symbols)) > 1:
            owners = ", ".join(sorted(set(symbols)))
            symbol = ws.by_id(sorted(set(symbols))[0])
            diags.append(Diagnostic(
                "ambiguous_alias", "warning",
                f"alias '{alias}' resolves to multiple symbols: {owners}",
                symbol.file if symbol else "<workspace>",
                symbol.line if symbol else 0))

    for d in ws.declarations:
        descriptor = d.type_descriptor
        for code, message in d._structured_issues():
            error(d, code, f"memory '{d.id}' {message}")

        if descriptor is None:
            error(d, "unknown_memory_type",
                  f"memory type '{d.kind}' is not defined by any loaded schema")
        else:
            for required in descriptor.required_fields:
                if _present(d, required):
                    continue
                code = "missing_evidence" if required == "evidence" else "missing_required_field"
                message = (
                    f"active {d.kind} '{d.name}' has no evidence block "
                    "(use lifecycle { status: candidate } for unconfirmed memories)"
                    if required == "evidence"
                    else f"memory type '{d.kind}' requires field '{required}'"
                )
                if required != "evidence" or d.status == "active":
                    error(d, code, message)

            if not descriptor.allow_extra_fields:
                unknown_fields = sorted(set(d.fields) - descriptor.allowed_fields)
                for field_name in unknown_fields:
                    error(d, "unknown_type_field",
                          f"memory type '{d.kind}' does not allow field '{field_name}'")

        # unresolved subject symbol
        subject = d.subject
        if subject and subject not in known:
            error(d, "unresolved_symbol", f"subject '{subject}' is not a declared symbol")

        # evidence capability (covers defaults and schemas that prefer a
        # capability over listing evidence in required_fields)
        if (descriptor is not None
                and descriptor.has_capability("requires_evidence")
                and d.status == "active"
                and d.evidence is None
                and "evidence" not in descriptor.required_fields):
            error(d, "missing_evidence",
                  f"active {d.kind} '{d.name}' has no evidence block "
                  "(use lifecycle { status: candidate } for unconfirmed memories)")

        # schemas can recommend explicit exceptions for constraints
        if (descriptor is not None
                and descriptor.has_capability("exceptions_recommended")
                and "exceptions" not in d.fields):
            warn(d, _code(d, "exceptions_recommended", "missing_recommended_exceptions"),
                 f"constraint '{d.id}' declares no exceptions; confirm it is "
                 f"truly unconditional or add e.g. [user_explicit_override]")

        # executable compliance guard is a capability, not a hard-coded type
        if "guard" in d.fields:
            guard = d.fields.get("guard")
            if descriptor is not None and not descriptor.has_capability("guardable"):
                error(d, "unsupported_type_capability",
                      f"memory type '{d.kind}' does not support guard")
            if not isinstance(guard, dict):
                error(d, "invalid_guard", f"memory '{d.id}' guard must be a nested block")
            else:
                unknown = sorted(set(guard) - _GUARD_FIELDS)
                if unknown:
                    warn(d, "unknown_guard_field",
                         f"memory '{d.id}' guard has unknown field(s): "
                         f"{', '.join(unknown)}")
                if not any(guard.get(key) for key in (
                        "deny_any", "deny_regex", "require_any", "require_regex")):
                    warn(d, "guard_without_rule",
                         f"memory '{d.id}' guard has no deny or require condition")
                for field_name in ("deny_regex", "require_regex"):
                    raw = guard.get(field_name, [])
                    patterns = raw if isinstance(raw, list) else [raw]
                    for pattern in patterns:
                        try:
                            re.compile(str(pattern))
                        except re.error as exc:
                            error(d, "invalid_guard_regex",
                                  f"memory '{d.id}' {field_name} pattern "
                                  f"{pattern!r} is invalid: {exc}")

        # force policy comes from the type descriptor
        if (descriptor is not None and d.force
                and descriptor.allowed_forces
                and d.force not in descriptor.allowed_forces):
            warn(d, "type_force_mismatch",
                 f"memory type '{d.kind}' does not allow force '{d.force}'; "
                 f"allowed: {', '.join(descriptor.allowed_forces)}")

        # Explicit validity applies to every declaration. Only temporal types
        # require an observation date and receive age-based reminders.
        if (descriptor is not None
                and (descriptor.has_capability("temporal")
                     or d._lifecycle_field("valid_until") is not None)
                and d.status == "active"):
            temporal = descriptor.has_capability("temporal")
            lifecycle = d.lifecycle
            valid_until = _parse_date(lifecycle.get("valid_until"))
            as_of = _parse_date(lifecycle.get("as_of"))
            stale_code = _code(d, "stale", "stale_memory")
            if valid_until is not None and valid_until < today:
                warn(d, stale_code,
                     f"memory '{d.id}' expired on {valid_until.isoformat()}")
            elif temporal and as_of is not None and (today - as_of).days > STALE_STATE_DAYS:
                warn(d, stale_code,
                     f"temporal memory '{d.id}' as_of {as_of.isoformat()} is older than "
                     f"{STALE_STATE_DAYS} days; re-confirm or supersede it")
            if temporal and as_of is None and "as_of" not in lifecycle:
                warn(d, stale_code, f"temporal memory '{d.id}' has no as_of date")

        # access policy is part of the universal declaration envelope
        access_key = "access_policy" if "access_policy" in d.fields else "access"
        if access_key in d.fields:
            policy = d.fields.get(access_key)
            if not isinstance(policy, dict):
                error(d, "invalid_access_policy",
                      f"memory '{d.id}' access policy must be a nested block")
            else:
                allowed_access = {"readers", "writers", "reviewers", "export"}
                unknown_access = sorted(set(policy) - allowed_access)
                if unknown_access:
                    warn(d, "unknown_access_policy_field",
                         f"memory '{d.id}' access policy has unknown field(s): "
                         f"{', '.join(unknown_access)}")

    # First-class explicit Edges use a reserved core envelope rather than a
    # workspace memory type. They require exact declaration ids and evidence
    # even while candidate because every lifecycle transition is review-gated.
    for edge in ws.explicit_edges:
        for code, message in _edge_issues(edge):
            error(edge, code, message)
        if edge.relation and ws.registry.resolve_edge_relation(edge.relation) is None:
            error(edge, "unknown_edge_relation",
                  f"explicit Edge '{edge.id}' uses unregistered relation '{edge.relation}'")

    seen_event_ids = set()
    for event in ws.edge_events:
        if event.id in seen_event_ids:
            error(event, "duplicate_edge_event_id",
                  f"edge lifecycle event '{event.id}' is declared more than once")
        seen_event_ids.add(event.id)
        for code, message in _event_issues(event):
            report = warn if code == "inactive_edge_event" else error
            report(event, code, message)

    # module size budget
    per_module = {}
    for d in ws.declarations:
        per_module.setdefault(d.module or "<no module>", []).append(d)
    for module, decls in per_module.items():
        if len(decls) > MODULE_MAX_DECLARATIONS:
            diags.append(Diagnostic(
                "module_too_large", "warning",
                f"module '{module}' has {len(decls)} declarations "
                f"(budget {MODULE_MAX_DECLARATIONS}); split it",
                decls[0].file, decls[0].line))

    # Compiler/link diagnostics use the same public Diagnostic shape.  Their
    # deterministic occurrence ordering puts real workspace source before
    # synthetic proposal markers, so a newly introduced duplicate remains
    # anchored to the proposal and the repair/review lane stays fail-closed.
    for item in compiled.diagnostics:
        diags.append(Diagnostic(*_diagnostic_values(item)))

    return sorted(diags, key=lambda x: (x.file, x.line, x.code, x.message))


def has_errors(diags: List[Diagnostic]) -> bool:
    return any(d.severity == "error" for d in diags)
