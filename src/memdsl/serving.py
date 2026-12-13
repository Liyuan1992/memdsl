"""Phase 5 access-filtered, quarantine-aware read envelopes.

The bounded query response and empty-check warning are shared with MCP v1.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Dict, List, Optional, Sequence, Tuple

from memdsl._wire import (
    clip_text as _clip, digest_json as _digest_json,
    fitting_prefix, json_size as _json_bytes,
)
from memdsl.compliance import (
    applicable_constraints_from,
    check_compliance,
)
from memdsl.model import RELATION_FIELDS, _declaration_fields, Declaration
from memdsl.query import build_resolved_evidence_pack
from memdsl.view import ResolvedView, _declaration_sort_key, _validate_scope


QUERY_SCHEMA = "memdsl.query.v2"
MCP_QUERY_SCHEMA = "memdsl.mcp.query.v2"
LIST_SCHEMA = "memdsl.list.v2"
MCP_LIST_SCHEMA = "memdsl.mcp.list.v2"
EXPLAIN_SCHEMA = "memdsl.explain.v2"
MCP_EXPLAIN_SCHEMA = "memdsl.mcp.explain.v2"
CHECK_SCHEMA = "memdsl.check.v2"
MCP_CHECK_SCHEMA = "memdsl.mcp.check.v2"
READ_CURSOR_VERSION = 1
DEFAULT_READ_MAX_BYTES = 16384
MIN_READ_MAX_BYTES = 1024
MAX_READ_MAX_BYTES = 1024 * 1024


class ResolvedCursorError(ValueError):
    """A Phase 5 list cursor is invalid, stale, or request-mismatched."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def build_resolved_query(
    view: ResolvedView,
    query: str,
    *,
    kinds: Optional[Sequence[str]] = None,
    types: Optional[Sequence[str]] = None,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    limit: int = 8,
    max_bytes: int = DEFAULT_READ_MAX_BYTES,
    schema_version: str = QUERY_SCHEMA,
) -> dict:
    """Build a bounded query v2 envelope over one enforced View."""
    byte_limit = _validated_bytes(max_bytes)
    query_text = str(query or "").strip()
    if not query_text:
        return _error(
            schema_version, "invalid", "query_required", view,
            ["Provide a non-empty query."], byte_limit)
    pack = build_resolved_evidence_pack(
        view,
        query_text,
        kinds=list(kinds) if kinds else None,
        types=list(types) if types else None,
        subject=subject or None,
        scope=scope,
        limit=max(0, min(50, int(limit))),
    )
    status = pack.status
    if (
        status == "no_match"
        and subject
        and any(item.subject == subject and (scope is None or item.scope == scope)
                for item in view.unauthorized)
    ):
        status = "unauthorized"
    payload = {
        "ok": status not in {"compiler_error", "unauthorized"},
        "schema_version": schema_version,
        "status": status,
        "view": view.envelope(include_diagnostics=False, include_quarantined=scope is None),
        "evidence_pack": pack.as_dict(),
        "completeness": (
            "blocked" if status in {"compiler_error", "unauthorized"}
            else "partial" if pack.trace.get("truncated") else "complete"),
        "truncated": bool(pack.trace.get("truncated")),
        "boundary": (
            "Only authoritative declarations can enter MUST/SHOULD/CONTEXT or "
            "compliance. Provisional and quarantined matches are fail-loud "
            "leads, not authority."
        ),
        "next_actions": _query_next_actions(status),
    }
    if status == "unauthorized":
        payload.pop("evidence_pack", None)
    return _fit_query_payload(payload, byte_limit)


def build_resolved_list(
    view: ResolvedView,
    *,
    kind: Optional[str] = None,
    memory_type: Optional[str] = None,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    limit: int = 100,
    max_bytes: int = DEFAULT_READ_MAX_BYTES,
    cursor: Optional[str] = None,
    include_provisional: bool = True,
    include_quarantined_metadata: bool = True,
    schema_version: str = LIST_SCHEMA,
) -> dict:
    """Build a bounded, cursor-bound declaration list v2."""
    byte_limit = _validated_bytes(max_bytes)
    page_limit = max(1, min(500, int(limit)))
    if view.blocked:
        return _error(
            schema_version, "compiler_error", "compiler_error", view,
            ["Run lint and repair the blocking identity/source diagnostics."],
            byte_limit,
        )
    requested_type = str(memory_type or kind or "").strip()
    requested_subject = str(subject or "").strip()
    _validate_scope(scope)
    source = list(view.authoritative)
    if include_provisional:
        source.extend(view.provisional)
    def filtered(items):
        return sorted(
            (item for item in items
             if not requested_type or item.kind == requested_type
             if scope is None or item.scope == scope
             if not requested_subject or item.subject == requested_subject),
            key=_declaration_sort_key,
        )

    declarations = filtered(source)
    quarantined = filtered(view.quarantined)
    request_hash = _digest_json({
        "schema_version": schema_version,
        "view_id": view.view_id,
        "type": requested_type,
        "subject": requested_subject,
        **({"scope": scope} if scope is not None else {}),
        "include_provisional": include_provisional,
        "include_quarantined_metadata": include_quarantined_metadata,
    })
    cursor_context = {
        "v": READ_CURSOR_VERSION,
        "source_fingerprint": view.context.source_fingerprint,
        "view_id": view.view_id, "request_hash": request_hash,
    }
    offset = 0
    if cursor:
        offset = _decode_cursor(cursor, cursor_context)
        if offset > len(declarations):
            raise ResolvedCursorError(
                "invalid_cursor", "cursor offset exceeds available declarations")

    unauthorized = bool(
        requested_subject
        and any(item.subject == requested_subject and (scope is None or item.scope == scope)
                for item in view.unauthorized)
        and not declarations
    )

    envelope = view.envelope(include_diagnostics=False, include_quarantined=False)

    show_preview = include_quarantined_metadata and not unauthorized

    def payload_for(selected: Sequence[dict]) -> dict:
        next_offset = offset + len(selected)
        has_more = next_offset < len(declarations)
        if unauthorized:
            status = "unauthorized"
        elif declarations:
            status = "ok"
        elif quarantined:
            status = "quarantined"
        else:
            status = "no_match"
        payload = {
            "ok": status not in {"unauthorized"},
            "schema_version": schema_version,
            "status": status,
            "view": envelope,
            "filters": {
                "type": requested_type or None,
                "subject": requested_subject or None,
                **({"scope": scope} if scope is not None else {}),
            },
            "returned_items": len(selected),
            "available_items": len(declarations),
            "items": list(selected),
            "truncated": has_more,
            "next_cursor": _encode_cursor(cursor_context, next_offset) if has_more else None,
            "completeness": (
                "blocked" if unauthorized else
                "partial" if has_more else "complete"),
            "next_actions": [
                "Continue with next_cursor using the same filters and View."
                if has_more else
                "Call explain on an authoritative or provisional id."
            ],
        }
        if show_preview:
            payload.update(view._quarantine_preview(quarantined, "quarantined_matches"))
        elif include_quarantined_metadata and quarantined and not unauthorized:
            payload["quarantined_matches_truncated"] = True
            payload.update(completeness="partial", truncated=True)
        return payload

    # The final page has no cursor. It may fit even when a shorter partial
    # page would exceed the byte limit because of its continuation metadata.
    page = [_list_item(view, item) for item in declarations[offset:offset + page_limit]]
    if (show_preview and quarantined and
            _json_bytes(payload_for(page[:1])) > byte_limit and
            _json_bytes(payload_for(page)) > byte_limit):
        show_preview = False
    if offset + len(page) == len(declarations):
        complete = payload_for(page)
        if _json_bytes(complete) <= byte_limit:
            return complete
        page = page[:-1]
    selected = fitting_prefix(
        page, lambda items: _json_bytes(payload_for(items)) <= byte_limit)
    if not selected and offset < len(declarations):
        return _budget_limited(schema_version, view, byte_limit)
    result = payload_for(selected)
    if _json_bytes(result) > byte_limit:
        result.pop("quarantined_matches", None)
        result.pop("quarantined_matches_truncated", None)
    return _fit_or_budget(result, schema_version, view, byte_limit)


def _legacy_list_page(view, declarations, render, *, filters, limit, max_bytes,
                      cursor, schema_version):
    """Keep the v1 item shape and total. Bind continuation to the exact selection."""
    context = {
        "v": READ_CURSOR_VERSION,
        "source_fingerprint": view.context.source_fingerprint,
        "view_id": view.view_id,
        "request_hash": _digest_json([schema_version, filters]),
    }
    offset = _decode_cursor(cursor, context) if cursor else 0
    total = len(declarations)
    if offset > total:
        raise ResolvedCursorError("invalid_cursor", "cursor offset exceeds available declarations")

    def payload_for(items):
        end = offset + len(items)
        more = end < total
        return {
            "schema_version": schema_version, "ok": True, "status": "ok",
            "total": total, "items": items, "truncated": more,
            "completeness": "partial" if more else "complete",
            "next_cursor": _encode_cursor(context, end) if more else None,
            "next_actions": ["Continue with next_cursor and the same filters."
                             if more else "Call memory_explain on an id to see its evidence and relations."],
        }

    page = [render(item) for item in declarations[offset:offset + limit]]
    # A cursor-free last page can be smaller than a shorter partial page.
    if offset + len(page) == total:
        full = payload_for(page)
        if _json_bytes(full) <= max_bytes:
            return full
        page = page[:-1]
    selected = fitting_prefix(page, lambda items: _json_bytes(payload_for(items)) <= max_bytes)
    if not selected:
        return _budget_limited(schema_version, view, max_bytes)
    return payload_for(selected)


def build_resolved_explain(
    view: ResolvedView,
    reference: str,
    *,
    max_bytes: int = DEFAULT_READ_MAX_BYTES,
    schema_version: str = EXPLAIN_SCHEMA,
) -> dict:
    """Explain one safely resolved declaration without serving quarantine."""
    byte_limit = _validated_bytes(max_bytes)
    ref = str(reference or "").strip()
    if not ref:
        return _error(
            schema_version, "invalid", "id_required", view,
            ["Pass one full declaration id or unique bare name."], byte_limit)
    if view.blocked:
        return _error(
            schema_version, "compiler_error", "compiler_error", view,
            ["Repair blocking identity diagnostics before reading declarations."],
            byte_limit,
        )
    if view.compiled is None:
        raise ValueError("ResolvedView is not bound to a compiled workspace")
    resolution = view.compiled.resolve_reference(ref)
    if resolution.status == "ambiguous":
        return _error(
            schema_version, "ambiguous", "ambiguous_reference", view,
            ["Pass a unique full declaration id."], byte_limit)
    declaration = resolution.declaration
    if declaration is None:
        return _error(
            schema_version, "not_found", "not_found", view,
            ["Use Catalog, query, or list to locate a declaration."], byte_limit)
    if any(id(item) == id(declaration) for item in view.unauthorized):
        return _error(
            schema_version, "unauthorized", "unauthorized", view,
            ["Use a trusted host principal with declaration read access."],
            byte_limit,
        )
    lane = view.lane_for(declaration)
    if lane in {"quarantined", "excluded"}:
        quarantined = lane == "quarantined"
        payload = {
            "ok": False,
            "schema_version": schema_version,
            "status": lane,
            "view": view.envelope(include_diagnostics=False),
            "id": declaration.id,
            "reasons": list(view.reasons_for(declaration)),
            "completeness": "blocked" if quarantined else "complete",
            "next_actions": [
                "Run lint, edit source, or submit a repair proposal; quarantined "
                "content is not served as authority." if quarantined else
                "Inspect lint/source history through the repair lane."
            ],
        }
        return _fit_or_budget(payload, schema_version, view, byte_limit)

    serviceable = {
        item.id for item in tuple(view.authoritative) + tuple(view.provisional)}
    def relations(edges, other):
        return [_edge_item(edge) for edge in edges.get(declaration.id, ())
                if edge.status == "resolved" and getattr(edge, other) in serviceable]

    outgoing = relations(view.compiled.outgoing, "target_id")
    incoming = relations(view.compiled.incoming, "source_id")
    payload = {
        "ok": True,
        "schema_version": schema_version,
        "status": "ok" if lane == "authoritative" else "provisional_only",
        "view": view.envelope(include_diagnostics=False),
        "classification": lane,
        "declaration": _declaration_payload(declaration, outgoing),
        "outgoing": outgoing,
        "incoming": incoming,
        "completeness": "complete",
        "truncated": False,
        "boundary": (
            "Evidence anchors this source declaration; classification controls "
            "runtime authority and graph visibility."
        ),
    }
    if _json_bytes(payload) > byte_limit:
        payload["declaration"].pop("evidence", None)
        payload["evidence_omitted_for_budget"] = True
        payload["completeness"] = "partial"
        payload["truncated"] = True
    if _json_bytes(payload) > byte_limit:
        payload["declaration"].pop("fields", None)
    return _fit_or_budget(payload, schema_version, view, byte_limit)


def build_resolved_check(
    view: ResolvedView,
    task: str,
    candidate: str,
    *,
    subject: Optional[str] = None,
    scope: Optional[str] = None,
    exceptions: Optional[Sequence[str]] = None,
    max_bytes: int = DEFAULT_READ_MAX_BYTES,
    schema_version: str = CHECK_SCHEMA,
) -> dict:
    """Evaluate compliance without silently omitting hidden/quarantined rules."""
    _validate_scope(scope)
    byte_limit = _validated_bytes(max_bytes)
    task_text = str(task or "").strip()
    candidate_text = str(candidate or "").strip()
    if not task_text or not candidate_text:
        return _error(
            schema_version, "invalid", "task_and_candidate_required", view,
            ["Provide both task and candidate."], byte_limit)
    if view.blocked:
        return _check_blocked(
            schema_version, "compiler_error", view, byte_limit,
            "Blocking compiler diagnostics make authoritative constraint "
            "evaluation incomplete.")

    def applicable(declarations):
        return applicable_constraints_from(
            declarations, task_text, candidate_text, subject=subject, scope=scope, include_invalid=True)

    pack = check_compliance(
        view, task_text, candidate_text, subject=subject, scope=scope, exceptions=exceptions,
    )
    if pack.verdict != "block" and applicable(view.unauthorized):
        return _check_blocked(
            schema_version, "unauthorized", view, byte_limit,
            "At least one potentially applicable constraint is not readable in "
            "this trusted-principal context; no id or count is disclosed.")

    quarantined_constraints = applicable(view.quarantined)
    if pack.verdict != "block" and quarantined_constraints:
        payload = _check_blocked(
            schema_version, "quarantined", view, byte_limit,
            "At least one potentially applicable constraint is quarantined; "
            "NEEDS_REVIEW is mandatory until source is repaired.")
        payload["quarantined_constraints"] = [
            {"id": item.id, "reasons": list(view.reasons_for(item))}
            for item in quarantined_constraints
        ]
        return _fit_blocked_check(payload, byte_limit)

    pack_payload = pack.as_dict()
    _sanitize_paths(pack_payload)
    pack_payload["candidate_sha256"] = hashlib.sha256(
        candidate_text.encode("utf-8")).hexdigest()
    pack_payload["candidate_chars"] = len(candidate_text)
    pack_payload.pop("candidate", None)
    payload = {
        "ok": True,
        "schema_version": schema_version,
        "status": pack.verdict,
        "view": view.envelope(include_diagnostics=False),
        "compliance_pack": pack_payload,
        "completeness": "complete",
        "truncated": False,
        "boundary": (
            "BLOCK forbids the candidate. NEEDS_REVIEW is not approval. "
            "Quarantined or unreadable applicable constraints never degrade to ALLOW."
        ),
    }
    _warn_empty_check(payload)
    return _fit_check(payload, byte_limit)


def _fit_check(payload, byte_limit):
    """Never erase an observed BLOCK or let a missing evaluation look like approval."""
    if _json_bytes(payload) <= byte_limit:
        return payload
    pack = payload["compliance_pack"]
    payload.pop("rendered_text", None)
    payload.update(truncated=True, completeness="partial")
    if "candidate" in pack:
        text = pack.pop("candidate")
        pack.update(candidate_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    candidate_chars=len(text))
    if _json_bytes(payload) <= byte_limit:
        return payload
    _strip_evidence(pack)
    if _json_bytes(payload) <= byte_limit:
        return payload
    verdict = "block" if pack["verdict"] == "block" else "needs_review"
    return {
        "schema_version": payload["schema_version"], "ok": False, "status": verdict,
        "verdict": verdict, "error": "budget_limited", "truncated": True,
        "completeness": "incomplete",
        "next_actions": ["Do not proceed. Increase max_bytes for the full evaluation."],
    }


def _warn_empty_check(payload: dict) -> None:
    """Keep the legacy verdict while making the lack of coverage explicit."""
    pack = payload["compliance_pack"]
    if pack["verdict"] != "allow" or pack["evaluated"]:
        return
    message = "No constraints were evaluated. ALLOW does not authorize the action."
    payload["coverage"] = "no_constraints_evaluated"
    payload["boundary"] += " " + message
    payload["next_actions"] = [
        "Verify the applicable subject and scope, then repeat the check before acting."
    ]
    if "rendered_text" in payload:
        payload["rendered_text"] += "\n\n" + message


def _check_blocked(
    schema_version: str,
    status: str,
    view: ResolvedView,
    byte_limit: int,
    reason: str,
) -> dict:
    payload = {
        "ok": False,
        "schema_version": schema_version,
        "status": status,
        "view": view.envelope(include_diagnostics=False),
        "verdict": "needs_review",
        "completeness": "blocked",
        "reason": reason,
        "next_actions": [
            "Repair source or obtain a trusted authorized evaluation, then rerun check."
        ],
    }
    return _fit_blocked_check(payload, byte_limit)


def _fit_blocked_check(payload, byte_limit):
    if _json_bytes(payload) <= byte_limit:
        return payload
    return {"schema_version": payload["schema_version"], "status": payload["status"],
            "ok": False, "verdict": "needs_review", "completeness": "blocked",
            "truncated": True, "next_actions": ["Do not proceed. Increase max_bytes for details."]}


def _query_next_actions(status: str) -> List[str]:
    if status == "compiler_error":
        return ["Run lint and repair blocking source diagnostics."]
    if status == "unauthorized":
        return ["Use a trusted host principal; do not infer hidden memory content."]
    if status == "quarantined":
        return ["Inspect authorized quarantine metadata and repair source."]
    if status == "provisional_only":
        return ["Treat matches as unconfirmed leads; they carry no authority."]
    if status == "no_match":
        return ["Retry with authorized workspace vocabulary or Catalog filters."]
    return ["Explain authoritative ids before citing their evidence."]


def _fit_query_payload(payload: dict, byte_limit: int, *, legacy_must=()) -> dict:
    """Fit canonical UTF-8 bytes without returning a partial hard rule or conflict."""
    pack = payload.get("evidence_pack", {})
    if pack.get("review_hints"):
        payload["next_actions"].append(
            "Review evidence_pack.review_hints before relying on the affected declarations.")
    if _json_bytes(payload) <= byte_limit:
        return payload
    _strip_evidence(pack)
    payload["truncated"] = True
    payload["completeness"] = "partial"
    if pack:
        pack["search_trace"]["truncated"] = True
        payload["next_actions"].append(
            "Partial result. Increase max_bytes before inferring that information is absent.")
    if _json_bytes(payload) <= byte_limit:
        return payload
    if "rendered_text" in payload:
        # v1 renders exceptions only in text. Preserve them in structured
        # MUST before dropping the duplicate rendering or shortening lanes.
        for row, declaration in zip(pack["must"], legacy_must):
            if "exceptions" in declaration.fields:
                row["exceptions"] = declaration.fields["exceptions"]
        del payload["rendered_text"]
        if _json_bytes(payload) <= byte_limit:
            return payload
    if "vocabulary" in payload:
        del payload["vocabulary"]
        payload["next_actions"] = [
            "Partial result. Retry with a larger max_bytes or browse memory_catalog."]
        if _json_bytes(payload) <= byte_limit:
            return payload

    # Never leave a two-ended conflict with one endpoint missing. References
    # can be either full ids or unique bare names. Hints use full ids.
    required = set()
    for conflict in pack.get("conflicts", ()):
        required.update((conflict["id"], conflict["conflicts_with"]))
    for hint in pack.get("review_hints", ()):
        required.add(hint["id"])
        required.update(hint["related_ids"])
    # A successful response must retain at least one actual hit. Do not
    # silently turn an active match into an empty or provisional-only pack.
    for lane in ("must", "should", "context", "provisional"):
        if pack.get(lane):
            required.add(pack[lane][0]["id"])
            break
    for lane in ("provisional", "context", "should"):
        items = pack.get(lane)
        if not isinstance(items, list) or not items:
            continue
        original = items[:]
        pinned = {i for i, item in enumerate(original)
                  if item["id"] in required or item["id"].partition(":")[2] in required}
        optional = [i for i in range(len(original)) if i not in pinned]
        if not optional:
            continue

        def select(prefix):
            keep = pinned.union(prefix)
            items[:] = [item for i, item in enumerate(original) if i in keep]
            return _json_bytes(payload) <= byte_limit

        if select([]):
            select(fitting_prefix(optional, select))
            return payload
    result = {
        "ok": False,
        "schema_version": payload["schema_version"],
        "status": "budget_limited",
        "completeness": "incomplete",
        "truncated": True,
        "next_actions": [
            "Increase max_bytes or narrow the query. No usable authority result fits."
        ],
    }
    if "view" in payload:
        # Quarantine and diagnostic metadata can itself exceed the budget.
        result["view"] = {k: payload["view"][k] for k in ("schema_version", "status", "view")}
    return result


def _strip_evidence(payload: dict) -> None:
    if not isinstance(payload, dict):
        return
    for lane in ("must", "should", "context", "provisional", "applicable_must", "applicable_constraints"):
        for item in payload.get(lane, []):
            if isinstance(item, dict):
                item.pop("evidence", None)


def _sanitize_paths(payload: dict) -> None:
    for value in payload.values():
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, dict):
                if isinstance(item.get("file"), str):
                    item["file"] = os.path.basename(item["file"])
                _sanitize_paths(item)


def _list_item(view: ResolvedView, declaration: Declaration) -> dict:
    return {
        **_declaration_fields(declaration, "id", "type", "runtime_role", "subject", "scope", "status"),
        "classification": view.lane_for(declaration),
        "claim": _clip(declaration.claim_text, 200),
        "has_evidence": bool(declaration.evidence),
    }


def _declaration_payload(declaration: Declaration, outgoing) -> dict:
    # Do not reintroduce filtered endpoints through raw fields or the second
    # representation of a relation. Rebuild only the visible, resolved links.
    relations = {}
    for edge in outgoing:
        relations.setdefault(edge["relation"], []).append(edge["target_id"])
    payload = {
        **_declaration_fields(declaration, "id", "type", "runtime_role", "capabilities", "name",
                              "module", "status", "subject", "scope", "confidence", "lifecycle", "claim"),
        "relations": relations,
        "fields": {
            key: value for key, value in declaration.fields.items()
            if key not in {"evidence", "access_policy", "access", "relations"}
            and key not in RELATION_FIELDS
        },
    }
    if declaration.evidence:
        payload["evidence"] = declaration.evidence
    return payload


def _edge_item(edge) -> dict:
    return {
        "edge_id": edge.edge_id,
        "source_id": edge.source_id,
        "relation": edge.relation,
        "target_id": edge.target_id,
        "provenance": "explicit",
    }


def _error(
    schema_version: str,
    status: str,
    error: str,
    view: ResolvedView,
    next_actions: Sequence[str],
    byte_limit: int,
) -> dict:
    payload = {
        "ok": False,
        "schema_version": schema_version,
        "status": status,
        "error": error,
        "view": view.envelope(include_diagnostics=False),
        "completeness": "blocked" if status != "not_found" else "complete",
        "next_actions": list(next_actions),
    }
    return _fit_or_budget(payload, schema_version, view, byte_limit)


def _budget_limited(
    schema_version: str,
    view: ResolvedView,
    byte_limit: int,
) -> dict:
    payload = {
        "ok": False,
        "schema_version": schema_version,
        "status": "budget_limited",
        "view": {
            "schema_version": "memdsl.resolved_view.v1",
            "status": view.status,
            "view": view.metadata(),
        },
        "completeness": "incomplete",
        "truncated": True,
        "next_actions": ["Increase max_bytes or narrow the request."],
    }
    if _json_bytes(payload) > byte_limit:
        raise ValueError("max_bytes is too small for the read envelope")
    return payload


def _fit_or_budget(
    payload: dict,
    schema_version: str,
    view: ResolvedView,
    byte_limit: int,
) -> dict:
    if _json_bytes(payload) <= byte_limit:
        return payload
    return _budget_limited(schema_version, view, byte_limit)


def _encode_cursor(context: dict, offset: int) -> str:
    payload = {**context, "offset": offset}
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str, context: dict) -> int:
    try:
        padding = "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(token + padding))
    except Exception as exc:
        raise ResolvedCursorError("invalid_cursor", "cursor is not valid") from exc
    if not isinstance(payload, dict):
        raise ResolvedCursorError("invalid_cursor", "cursor is not an object")
    if payload.get("v") != context["v"]:
        raise ResolvedCursorError("invalid_cursor", "cursor version is unsupported")
    if payload.get("source_fingerprint") != context["source_fingerprint"]:
        raise ResolvedCursorError("cursor_stale", "Source changed since first page")
    if payload.get("view_id") != context["view_id"]:
        raise ResolvedCursorError("cursor_stale", "ResolvedView changed since first page")
    if payload.get("request_hash") != context["request_hash"]:
        raise ResolvedCursorError("cursor_mismatch", "cursor belongs to another request")
    offset = payload.get("offset")
    if type(offset) is not int or offset < 0:
        raise ResolvedCursorError("invalid_cursor", "cursor offset is invalid")
    return offset


def _validated_bytes(value: int) -> int:
    if type(value) is not int:
        raise ValueError("max_bytes must be an integer")
    parsed = value
    if parsed < MIN_READ_MAX_BYTES or parsed > MAX_READ_MAX_BYTES:
        raise ValueError(
            f"max_bytes must be between {MIN_READ_MAX_BYTES} and "
            f"{MAX_READ_MAX_BYTES}")
    return parsed
