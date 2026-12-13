"""Deterministic compliance preflight for schema-defined constraints.

The EvidencePack contract makes applicable constraints visible.  The
CompliancePack contract takes the next step: it checks a proposed action or
draft against machine-readable ``guard`` clauses on enforceable types.

Natural-language rules without an executable guard are never guessed at by
the reference implementation.  They produce ``needs_review`` so callers can
route them to a person or a semantic evaluator.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import chain
from typing import Dict, List, Optional, Sequence

from memdsl.compiler import WorkspaceInput
from memdsl.lexical import query_terms
from memdsl.model import _declaration_fields, Declaration
from memdsl.view import ResolvedView, _readable, _validate_scope, resolve_view


VERDICTS = ("allow", "block", "needs_review")
GUARD_MATCH_FIELDS = (
    "when_any",
    "deny_any",
    "deny_regex",
    "require_any",
    "require_regex",
)
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "before", "by", "for",
    "from", "in", "is", "it", "of", "on", "or", "the", "this", "to",
    "with", "my", "me", "i", "user", "never", "must", "any",
}


def _values(value) -> List[str]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    return [str(item).strip() for item in values if str(item).strip()]


def _contains(text: str, patterns: Sequence[str]) -> List[str]:
    lowered = text.lower()
    return [pattern for pattern in patterns if pattern.lower() in lowered]


def _regex_matches(text: str, patterns: Sequence[str]) -> List[str]:
    matched: List[str] = []
    for pattern in patterns:
        try:
            if re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE):
                matched.append(pattern)
        except re.error:
            # The linter reports invalid patterns.  The checker still fails
            # safely if called on an unlinted workspace.
            continue
    return matched


def _terms(text: str) -> set:
    return set(query_terms(text, stopwords=_STOPWORDS))


def _decl_dict(decl: Declaration) -> dict:
    result = _declaration_fields(decl, "id", "type", "kind", "runtime_role", "capabilities",
                                 "rule", "force", "scope", "subject", "status", "lifecycle", "file", "line")
    if decl.evidence:
        result["evidence"] = decl.evidence
    return result


def _ref(decl: Declaration) -> dict:
    return {
        **_declaration_fields(decl, "id", "type", "runtime_role", "status", "lifecycle"),
        # v0.4 compatibility for clients that still read boundary_id.
        "boundary_id": decl.id,
    }


@dataclass
class CompliancePack:
    task: str
    candidate: str
    subject: str = ""
    scope: str = ""
    asserted_exceptions: List[str] = field(default_factory=list)
    verdict: str = "allow"
    applicable_must: List[Declaration] = field(default_factory=list)
    evaluated: List[dict] = field(default_factory=list)
    violations: List[dict] = field(default_factory=list)
    exceptions_applied: List[dict] = field(default_factory=list)
    unknowns: List[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "task": self.task,
            "candidate": self.candidate,
            "subject": self.subject,
            "scope": self.scope,
            "asserted_exceptions": list(self.asserted_exceptions),
            "verdict": self.verdict,
            "applicable_must": [_decl_dict(d) for d in self.applicable_must],
            "applicable_constraints": [_decl_dict(d) for d in self.applicable_must],
            "evaluated": list(self.evaluated),
            "violations": list(self.violations),
            "exceptions_applied": list(self.exceptions_applied),
            "unknowns": list(self.unknowns),
        }

    def render_json(self) -> str:
        return json.dumps(self.as_dict(), indent=2, ensure_ascii=False)

    def render_text(self) -> str:
        lines = [f"VERDICT: {self.verdict.upper()}", "", "APPLICABLE MUST"]
        if self.applicable_must:
            for decl in self.applicable_must:
                lifecycle = json.dumps(
                    decl.lifecycle, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"))
                lines.append(
                    f"- [{decl.id}] {decl.claim_text} "
                    f"[status={decl.status}; runtime_role={decl.runtime_role}; "
                    f"lifecycle={lifecycle}]")
        else:
            lines.append("- (none)")
        if self.violations:
            lines.extend(["", "VIOLATIONS"])
            for item in self.violations:
                matched = ", ".join(item.get("matched", []))
                suffix = f" (matched: {matched})" if matched else ""
                lines.append(
                    f"- [{item['id']}] {item['reason']}{suffix}")
        if self.exceptions_applied:
            lines.extend(["", "EXCEPTIONS APPLIED"])
            for item in self.exceptions_applied:
                lines.append(
                    f"- [{item['id']}] {', '.join(item['exceptions'])}")
        if self.unknowns:
            lines.extend(["", "NEEDS REVIEW"])
            for item in self.unknowns:
                source = f"[{item['id']}] " if "id" in item else ""
                lines.append(f"- {source}{item['reason']}")
        return "\n".join(lines)


def applicable_constraints(
    ws,
    task: str,
    candidate: str = "",
    *,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
) -> List[Declaration]:
    """Return schema-defined constraints relevant to a proposed action.

    Compliance applicability is deliberately narrower than EvidencePack
    retrieval.  EvidencePack may fan MUST rules out through a shared subject
    to maximize visibility; an enforcement decision only accepts global
    constraints, an explicit subject/scope match, or direct lexical overlap
    with the memory itself.  A declaration superseded by another
    declaration is excluded even when its status field was not updated yet.
    """
    view = ws if isinstance(ws, ResolvedView) else resolve_view(ws)
    return applicable_constraints_from(
        view.authoritative,
        task,
        candidate,
        subject=subject,
        scope=scope,
    )


def applicable_constraints_from(
    declarations: Iterable[Declaration],
    task: str,
    candidate: str = "",
    *,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    include_invalid: bool = False,
) -> List[Declaration]:
    """Evaluate applicability over an already authorized/classified sequence."""
    _validate_scope(scope)
    query = "\n".join(part for part in (task, candidate) if part).strip()
    query_terms = _terms(query)
    selected: Dict[str, Declaration] = {}
    for decl in declarations:
        if decl.runtime_role != "constraint":
            continue
        status = decl.status
        if status != "active" and not (include_invalid and status == "invalid" and decl._potentially_active):
            continue
        guard = decl.fields.get("guard")
        if (decl.scope == "global"
                or (subject and decl.subject == subject)
                or (scope and decl.scope == scope)
                or not query_terms.isdisjoint(_terms(decl.searchable_text()))
                or (isinstance(guard, dict) and _contains(query, _values(guard.get("when_any"))))):
            selected[decl.id] = decl
    # Enforcement must not silently drop a rule because a retrieval-style
    # result limit was reached.
    return sorted(selected.values(), key=lambda d: d.id)


def applicable_boundaries(
    ws: WorkspaceInput,
    task: str,
    candidate: str = "",
    *,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
) -> List[Declaration]:
    """Backward-compatible alias for :func:`applicable_constraints`."""
    return applicable_constraints(
        ws, task, candidate, subject=subject, scope=scope)


def check_compliance(
    ws,
    task: str,
    candidate: str,
    *,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    exceptions: Optional[Sequence[str]] = None,
) -> CompliancePack:
    """Build a fail-safe CompliancePack for a proposed action or draft."""
    pack = _compliance_request(task, candidate, subject, scope, exceptions)
    view = ws if isinstance(ws, ResolvedView) else resolve_view(ws)
    pack.applicable_must = applicable_constraints(
        view, pack.task, pack.candidate, subject=subject, scope=scope)
    if view.enforcement_active:
        # Never publish the identity or number of inaccessible obligations.
        # A definite violation of another rule still takes priority.
        unavailable = chain(view.unauthorized, view.quarantined, view._expiry_gaps())
        if view.blocked or applicable_constraints_from(
                unavailable, pack.task, pack.candidate, subject=subject, scope=scope, include_invalid=True):
            pack.unknowns.append({"reason": "An applicable constraint could not be evaluated."})
    elif view.compiled:
        # Report/legacy reads have no quarantine envelope.
        invalid = view.compiled.by_status.get("invalid", ())
        if invalid and applicable_constraints_from(
                invalid, pack.task, pack.candidate, subject=subject, scope=scope, include_invalid=True):
            pack.unknowns.append({"reason": "An applicable constraint has invalid lifecycle or evidence."})
    return _evaluate_constraints(pack, view)


def execute_confirmed_constraints(
    ws_or_view,
    task: str,
    candidate: str,
    *,
    constraint_ids: Iterable[str],
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    asserted_exceptions: Optional[Sequence[str]] = None,
) -> CompliancePack:
    """Execute confirmed canonical IDs and mandatory globals in ID order.

    The host supplies the applicable non-global IDs for this request and
    handles uncertainty in their selection. Only uniquely identified, readable
    active constraints in the authoritative lane can execute. Subject and
    scope are recorded for audit. The same guards, triggers and declared
    exceptions as check_compliance determine the verdict. An unavailable
    mandatory rule contributes an anonymous unknown. A blocked view or any
    invalid explicit ID rejects the whole request with a generic ValueError.
    Quarantine and strict views enforce access during authority resolution.
    A report checkout with a global superseded only by an unreadable source
    leaves the mandatory decision incomplete.
    """
    error = "Confirmed constraints are unavailable for this request."
    if (not isinstance(constraint_ids, Iterable)
            or isinstance(constraint_ids, (str, bytes, Mapping))):
        raise ValueError(error)
    requested = set()
    for item in constraint_ids:
        if not isinstance(item, str) or not item:
            raise ValueError(error)
        requested.add(item)

    # A single string is iterable, but its characters are not assertions.
    if asserted_exceptions is not None and (
        not isinstance(asserted_exceptions, Sequence)
        or isinstance(asserted_exceptions, (str, bytes))
        or any(not isinstance(token, str) for token in asserted_exceptions)
    ):
        raise ValueError("asserted_exceptions must be a sequence of exception names.")

    view = (
        ws_or_view if isinstance(ws_or_view, ResolvedView) else resolve_view(ws_or_view)
    )
    if view.blocked:
        raise ValueError(error)
    occurrences = Counter(
        item.id
        for lane in (view.authoritative, view.provisional, view.quarantined, view.excluded)
        for item in lane
    )
    selected = {}
    incomplete = _unavailable_global(view)
    for item in view.authoritative:
        if item.runtime_role != "constraint" or item.status != "active":
            continue
        mandatory = item.scope == "global"
        if not mandatory and item.id not in requested:
            continue
        if occurrences[item.id] != 1 or not _readable(item, view.context):
            incomplete = incomplete or mandatory
            continue
        selected[item.id] = item
    if requested.difference(selected):
        raise ValueError(error)
    pack = _compliance_request(task, candidate, subject, scope, asserted_exceptions)
    pack.applicable_must = [selected[key] for key in sorted(selected)]
    if incomplete:
        pack.unknowns.append({"reason": "A mandatory constraint could not be evaluated."})
    return _evaluate_constraints(pack, view)


def _unavailable_global(view: ResolvedView) -> bool:
    def mandatory(item: Declaration) -> bool:
        return (item.scope == "global" and item._potentially_active
                and item.runtime_role == "constraint")

    if view.compiled and any(mandatory(item) for item in view.compiled.by_status.get("invalid", ())):
        return True
    if any(mandatory(item) for lane in (view.unauthorized, view.quarantined) for item in lane):
        return True
    if view.enforcement_active:
        return any(mandatory(item) for item in view._expiry_gaps())

    # Report authority uses all source revisions, regardless of their readers.
    # An active global can be absent solely because of an unreadable revision.
    superseded = {item.id for item in view.excluded if mandatory(item)}
    if superseded and view.compiled is not None:
        for edge in view.compiled.authoritative_supersedes:
            if edge.target_id in superseded:
                source = view.compiled.resolved_by_id[edge.source_id]
                if _readable(source, view.context):
                    superseded.discard(edge.target_id)
    return bool(superseded)


def _compliance_request(task, candidate, subject, scope, exceptions) -> CompliancePack:
    _validate_scope(scope)
    return CompliancePack(
        task=str(task or "").strip(),
        candidate=str(candidate or "").strip(),
        subject=str(subject or ""),
        scope=str(scope or ""),
        asserted_exceptions=sorted({
            str(item).strip() for item in (exceptions or []) if str(item).strip()
        }),
    )


def _evaluate_constraints(pack: CompliancePack, view: ResolvedView) -> CompliancePack:
    exceptions = set(pack.asserted_exceptions)
    combined = "\n".join(part for part in (pack.task, pack.candidate) if part)
    for decl in pack.applicable_must:
        ref = _ref(decl)
        status = _evaluate_guard(pack, decl, ref, exceptions, combined, view)
        pack.evaluated.append({**ref, "status": status})

    if pack.violations:
        pack.verdict = "block"
    elif pack.unknowns:
        pack.verdict = "needs_review"
    else:
        pack.verdict = "allow"
    return pack


def _evaluate_guard(pack, decl, ref, supplied_exceptions, combined, view) -> str:
    applied = sorted(set(_values(decl.fields.get("exceptions"))) & supplied_exceptions)
    guard = decl.fields.get("guard")
    if isinstance(guard, dict):
        when = _values(guard.get("when_any"))
        if when and not _contains(combined, when):
            return "not_triggered"

    def needs_review(reason):
        pack.unknowns.append({**ref, "reason": reason, "rule": decl.claim_text})
        return "needs_review"

    def clearance():
        # An explicit violation still blocks; a waiver or a positive result
        # requires current, verifiable premises.
        inactive, incomplete = view._dependency_review(decl.id)
        if inactive or incomplete:
            return needs_review("A required premise could not be verified.")
        if applied:
            pack.exceptions_applied.append({**ref, "exceptions": applied, "rule": decl.claim_text})
            return "exception_applied"
        return "passed"

    if applied:
        return clearance()

    if not isinstance(guard, dict):
        return needs_review("constraint has no executable guard")
    if not (decl.has_capability("enforceable") and decl.has_capability("guardable")):
        return needs_review(f"memory type '{decl.kind}' is a constraint but does not "
                            "declare enforceable + guardable capabilities")

    invalid_regex = []
    for field in ("deny_regex", "require_regex"):
        for pattern in _values(guard.get(field)):
            try:
                re.compile(pattern)
            except re.error as exc:
                invalid_regex.append(f"{field}={pattern!r}: {exc}")
    if invalid_regex:
        return needs_review("invalid guard regex: " + "; ".join(invalid_regex))

    reasons = []
    matched = set()
    actionable = False
    for field, matcher, required, reason in _GUARD_CONDITIONS:
        patterns = _values(guard.get(field))
        if not patterns:
            continue
        actionable = True
        hits = matcher(pack.candidate, patterns)
        if (required and not hits) or (not required and hits):
            reasons.append(reason)
            matched.update(patterns if required else hits)
    if not actionable:
        return needs_review("guard has no deny or require condition")
    if not reasons:
        return clearance()

    finding = {
        **ref,
        "rule": decl.claim_text,
        "reason": "; ".join(reasons),
        "matched": sorted(matched),
        "file": decl.file,
        "line": decl.line,
    }
    if decl.evidence:
        finding["evidence"] = decl.evidence
    pack.violations.append(finding)
    return "violated"


_GUARD_CONDITIONS = (
    ("deny_any", _contains, False, "candidate contains a denied phrase"),
    ("deny_regex", _regex_matches, False, "candidate matches a denied pattern"),
    ("require_any", _contains, True, "candidate is missing a required phrase"),
    ("require_regex", _regex_matches, True, "candidate is missing a required pattern"),
)
