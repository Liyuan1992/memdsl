"""Replayable review reporting and optional current revision verification.

Historical routing and statistics always use immutable assessment snapshots.
Only the operational digest can additionally use a resolved view to verify
that an approved correction is effective now.

Callers are expected to obtain entries with
``ReviewStore.audit_entries(strict=True)``.  The replay functions are pure and
return plain JSON-compatible dictionaries suitable for the CLI and MCP
surfaces.  :func:`record_post_review` is the one mutating helper; it appends a
``post_review`` event through :meth:`ReviewStore.record_audit` and never edits
proposal or memory source files.
"""

from __future__ import annotations

import copy
import datetime as _dt
from collections import defaultdict
from typing import Dict, List, Mapping, Optional, Sequence, Tuple, TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - imported only for static checking
    from memdsl.review import Proposal, ReviewStore
    from memdsl.view import ResolvedView


LEGACY_UNKNOWN = "legacy_unknown"
_SUMMARY_FIELDS = (
    "route", "rule", "assessment_hash", "content_hash", "post_review_verdict",
)
REVIEW_FIELDS = (*_SUMMARY_FIELDS, "post_review_reason")
_REVISION_ACTION = (
    "create a schema-valid active proposal whose supersedes relation targets the flagged declaration, "
    "then approve it manually"
)
POST_REVIEW_VERDICTS = frozenset({"confirm", "flag"})

_GROUP_FIELDS = (
    "kind",
    "runtime_role",
    "rule",
    "client",
    "policy_hash",
    "evidence_verifier",
)

_COUNT_FIELDS = (
    "proposed",
    "queued",
    "would_auto_approve_shadow",
    "sampled_to_queue",
    "human_approved",
    "human_rejected",
    "sampled_human_approved",
    "sampled_human_rejected",
    "auto_approved",
    "post_review_confirmed",
    "post_review_flagged",
    "post_review_changes",
    "no_op",
)


def proposal_summary(proposal: Proposal, review: dict, *, fields=_SUMMARY_FIELDS) -> dict:
    """Attach audit fields to one summary. MCP omits the post-review reason."""
    summary = proposal.summary()
    for key in fields:
        summary[key] = review.get(key, LEGACY_UNKNOWN if key in ("route", "rule") else "")
    return summary


def proposal_review_metadata(
    entries: Sequence[Mapping[str, object]],
) -> Dict[str, dict]:
    """Return latest routing and post-review metadata keyed by proposal id.

    Multiple ``post_review`` events remain in the ledger, but only the latest
    verdict is exposed as the effective verdict.  ``post_review_changes`` is
    the number of verdict transitions (repeating the same verdict is not a
    change).
    """

    replay = _replay(entries)
    metadata = _metadata_from_replay(replay)
    return {
        proposal_id: _public_metadata(item)
        for proposal_id, item in sorted(metadata.items())
    }


def review_stats(entries: Sequence[Mapping[str, object]]) -> dict:
    """Replay review statistics from route/no-op snapshots and decisions.

    Grouping never consults the current registry.  Proposals predating route
    snapshots are placed in one ``legacy_unknown`` group rather than guessed
    from their current declaration type.
    """

    replay = _replay(entries)
    metadata = _metadata_from_replay(replay)
    groups: Dict[Tuple[str, ...], dict] = {}

    def group_for(values: Mapping[str, object]) -> dict:
        key = tuple(_text(values.get(field)) or LEGACY_UNKNOWN
                    for field in _GROUP_FIELDS)
        if key not in groups:
            groups[key] = {**dict(zip(_GROUP_FIELDS, key)), **dict.fromkeys(_COUNT_FIELDS, 0)}
        return groups[key]

    for proposal_id, item in metadata.items():
        group = group_for(item)
        record = replay["proposals"][proposal_id]
        route = item["route"]
        group["proposed"] += record.get("propose") is not None
        group["queued"] += route == "queued" or (route == LEGACY_UNKNOWN and item["status"] == "pending")
        group["would_auto_approve_shadow"] += (
            item["decision"] == "queue" and item["eligible_route"] == "auto_approve" and route == "queued")
        for field in ("sampled_to_queue", "auto_approved"):
            group[field] += item[field]

        decision = record.get("decision", {})
        action = _text(decision.get("action"))
        human_approved = action == "approve" and not _text(decision.get("by")).startswith("policy:")
        for outcome, applies in (("human_approved", human_approved), ("human_rejected", action == "reject")):
            group[outcome] += applies
            group["sampled_" + outcome] += applies and item["sampled_to_queue"]

        group["post_review_confirmed"] += item["post_review_verdict"] == "confirm"
        group["post_review_flagged"] += item["post_review_verdict"] == "flag"
        group["post_review_changes"] += item["post_review_changes"]

    # A no-op is an attempted submission rather than a proposal.  Its own
    # immutable input_snapshot provides the grouping dimensions.
    for wrapped in replay["no_ops"]:
        event = wrapped["entry"]
        group = group_for(_group_values(_route_fields(event)))
        group["no_op"] += 1

    group_rows = [groups[key] for key in sorted(groups)]
    for row in group_rows:
        _add_rates(row)

    totals = {field: sum(row[field] for row in group_rows)
              for field in _COUNT_FIELDS}
    _add_rates(totals)
    post_review_history = [
        {
            "proposal_id": proposal_id,
            "events": item["post_review_events"],
            "changes": item["post_review_changes"],
            "latest_verdict": item["post_review_verdict"],
        }
        for proposal_id, item in sorted(metadata.items())
        if item["post_review_events"]
    ]
    return {
        "schema_version": "memdsl.review.stats.v1",
        "totals": totals,
        "groups": group_rows,
        "post_review_history": post_review_history,
    }


def review_digest(
    entries: Sequence[Mapping[str, object]],
    *,
    since: Optional[str] = None,
    view: Optional[ResolvedView] = None,
) -> dict:
    """Build an operational digest from strict audit entries.

    An explicit ``since`` is inclusive.  Without one, the most recently
    appended ``digest`` event is the cursor; append order is then used so that
    events written in the same second as the cursor are not lost.  Operational
    backlog and unresolved attention are always listed, while ``new_since``
    and ``activity`` identify what changed after the cursor.

    A decision in the ledger is distinct from a currently effective revision.
    Without a view, ``revision_resolved`` is unknown (None) and flags stay in
    attention. Bare targets require unique resolution by the compiler.
    """

    replay = _replay(entries)
    metadata = _metadata_from_replay(replay)
    cursor = _digest_cursor(replay["entries"], since)

    revisions = _revision_index(metadata, replay["proposals"], view)

    sections = {name: [] for name in (
        "pending", "sampled_queue", "auto_approvals", "unaudited_auto_approvals",
        "latest_flags", "revision_needed",
    )}

    for proposal_id, item in sorted(metadata.items()):
        base = _digest_item(item, cursor)
        if item["status"] == "pending":
            sections["pending"].append(base)
            if item["sampled_to_queue"]:
                sections["sampled_queue"].append(copy.deepcopy(base))
        if item["auto_approved"]:
            sections["auto_approvals"].append(base)
            if not item["post_review_events"]:
                unaudited_item = copy.deepcopy(base)
                unaudited_item["next_action"] = "post-review confirm or flag"
                sections["unaudited_auto_approvals"].append(unaudited_item)
        if item["post_review_verdict"] == "flag":
            correction = revisions(item)
            flag_item = copy.deepcopy(base)
            flag_item.update({
                "flag_reason": item["post_review_reason"],
                "flagged_at": item["post_review_ts"],
                **correction,
            })
            sections["latest_flags"].append(flag_item)
            if not correction["revision_resolved"]:
                action = _REVISION_ACTION
                if correction["revision_approved"] is not False:
                    action = ("verify the approved supersedes relation against the current workspace"
                              if view is None else
                              "check the approved supersedes chain for inactive, changed or competing revisions")
                sections["revision_needed"].append({**copy.deepcopy(flag_item), "next_action": action})

    for items in sections.values():
        _sort_digest_items(items)

    attention: List[dict] = []
    seen = set()
    for priority, attention_type, section in (
        (1, "revision_needed", "revision_needed"),
        (2, "unaudited_auto_approval", "unaudited_auto_approvals"),
        (3, "sampled_queue", "sampled_queue"),
        (4, "pending", "pending"),
    ):
        items = sections[section]
        for item in items:
            proposal_id = item["proposal_id"]
            if proposal_id in seen:
                continue
            seen.add(proposal_id)
            attention_item = copy.deepcopy(item)
            attention_item["priority"] = priority
            attention_item["attention_type"] = attention_type
            attention.append(attention_item)

    activity = [
        {key: _text(wrapped["entry"].get(key)) for key in ("ts", "action", "proposal_id")}
        for wrapped in replay["entries"]
        if _text(wrapped["entry"].get("action")) != "digest" and _is_recent(wrapped, cursor)
    ]

    through = ""
    if replay["entries"]:
        through = _text(replay["entries"][-1]["entry"].get("ts"))
    counts = {name: len(items) for name, items in sections.items()}
    counts.update(attention=len(attention), events_since=len(activity))
    return {
        "schema_version": "memdsl.review.digest.v1",
        "revision_view_id": view.view_id if view is not None else None,
        "since": cursor["since"],
        "cursor_source": cursor["source"],
        "through": through,
        "counts": counts,
        **sections,
        "attention": attention,
        "activity": activity,
    }


def _revision_index(metadata, proposals, view):
    """Index approved references once, preserving unknown bare targets."""
    compiled = view.compiled if view is not None else None
    if view is not None and compiled is None:
        raise ValueError("revision verification requires a bound ResolvedView")
    approvals = defaultdict(lambda: defaultdict(set))
    bindings = {}
    unresolved_names = set()
    for pid, item in metadata.items():
        if item["status"] != "approved":
            continue
        decision = proposals[pid]["decision"]
        source = _nested_mapping(decision, "approved_source")
        # Older decisions only recorded raw references in their route.
        targets = _string_list(source.get("supersedes")) if source else item["supersedes"]
        declaration_id = decision.get("declaration", item["declaration_id"])
        digest = source.get("content_hash", item["content_hash"])
        # A routed proposal may inherit its destination's module. Only a
        # decision binding both digests can attest to that transformation.
        if item["content_hash"] and source.get("proposal_hash", digest) != item["content_hash"]:
            digest = ""
        binding = bindings[pid] = (declaration_id, digest)
        for target in targets:
            if ":" not in target:
                resolved = compiled.resolve_reference(target).target_id if compiled else None
                if not resolved:
                    unresolved_names.add(target)
                    continue
                target = resolved
            approvals[target][binding].add(pid)

    def correction(flag):
        target = flag["declaration_id"]
        approved = sorted(pid for group in approvals[target].values() for pid in group)
        ambiguous = target.partition(":")[2] in unresolved_names
        effective = []
        binding = bindings.get(flag["proposal_id"])
        if approved and compiled and not view.blocked and binding and binding[0] == target:
            effective = _effective_corrections(target, binding[1], view, approvals)
        return {
            "superseding_proposal_ids": approved,
            "revision_approved": None if ambiguous and not approved else bool(approved),
            "effective_superseding_proposal_ids": effective,
            "revision_resolved": bool(effective) if view is not None else None,
        }

    return correction


def _effective_corrections(start, approved_hash, view, approvals):
    """Require one current head and verified approval of every link to it."""
    from itertools import chain
    from memdsl.compiler import _supersession_walk
    from memdsl.policy import declaration_content_hash

    compiled = view.compiled
    original = compiled.resolved_by_id.get(start)
    if (start not in compiled._successors or original is None
            or declaration_content_hash(original) != approved_hash):
        return []

    direct = set()
    heads = 0
    root = (start, compiled._successors[start])
    for target, successors in chain([root], _supersession_walk(compiled, start)):
        item = compiled.resolved_by_id[target]
        if not successors:
            if view.lane_for(item) != "authoritative" or heads:
                return []
            heads += 1
            continue
        if view.lane_for(item) != "excluded" or set(view.reasons_for(item)) - {"superseded"}:
            return []
        for source in successors:
            digest = declaration_content_hash(compiled.resolved_by_id[source])
            matched = approvals[target].get((source, digest))
            if not matched:
                return []
            if target == start:
                direct.update(matched)
    return sorted(direct) if heads else []


def record_post_review(
    store: "ReviewStore",
    proposal_id: str,
    *,
    verdict: str,
    reason: str = "",
    by: str = "human",
) -> dict:
    """Append a human ``confirm`` or ``flag`` for a policy auto-approval.

    The helper validates eligibility against strict audit replay, records the
    route assessment hash, and leaves the proposal and all ``.mem`` files
    untouched.
    """

    clean_id = _single_line(proposal_id, "proposal_id", allow_empty=False)
    clean_verdict = _single_line(verdict, "verdict", allow_empty=False)
    if clean_verdict not in POST_REVIEW_VERDICTS:
        raise ValueError("verdict must be 'confirm' or 'flag'")
    clean_reason = _single_line(reason, "reason", allow_empty=True)
    clean_by = _single_line(by, "by", allow_empty=False)
    if clean_by.startswith("policy:"):
        raise ValueError("post-review actor must be human, not a policy actor")

    before_entries = store.audit_entries(strict=True)
    before = proposal_review_metadata(before_entries).get(clean_id)
    if before is None:
        status = "not_found"
    elif not before["auto_approved"]:
        status = "not_auto_approved"
    elif not before["assessment_hash"]:
        status = "missing_assessment_hash"
    else:
        status = ""
    if status:
        return {"ok": False, "status": status, "proposal_id": clean_id}

    assessment_hash = before["assessment_hash"]
    previous_verdict = before["post_review_verdict"]
    details = {
        "by": clean_by,
        "verdict": clean_verdict,
        "assessment_hash": assessment_hash,
    }
    if clean_reason:
        details["reason"] = clean_reason
    store.record_audit("post_review", clean_id, **details)

    after = proposal_review_metadata(
        store.audit_entries(strict=True))[clean_id]
    result = {
        "ok": True,
        "status": "post_review_recorded",
        "action": "post_review",
        "proposal_id": clean_id,
        "verdict": clean_verdict,
        "reason": clean_reason,
        "by": clean_by,
        "assessment_hash": assessment_hash,
        "previous_verdict": previous_verdict,
        "post_review_events": after["post_review_events"],
        "post_review_changes": after["post_review_changes"],
    }
    if clean_verdict == "flag":
        result["next_action"] = _REVISION_ACTION
    return result


def _replay(entries: Sequence[Mapping[str, object]]) -> dict:
    wrapped_entries = []
    proposals: Dict[str, dict] = {}
    no_ops = []
    for index, raw in enumerate(entries):
        if not isinstance(raw, Mapping):
            raise TypeError(f"audit entry {index + 1} must be an object")
        event = copy.deepcopy(dict(raw))
        wrapped = {"index": index, "entry": event}
        wrapped_entries.append(wrapped)
        action = _text(event.get("action"))
        proposal_id = _text(event.get("proposal_id"))
        if action == "no_op":
            no_ops.append(wrapped)
            continue
        if not proposal_id:
            continue
        record = proposals.setdefault(proposal_id, {"post_reviews": []})
        record["latest"] = wrapped
        if action in ("propose", "route", "route_fallback"):
            record[action] = event
        elif action in ("approve", "reject"):
            record["decision"] = event
        elif action == "post_review":
            record["post_reviews"].append(event)
    return {
        "entries": wrapped_entries,
        "proposals": proposals,
        "no_ops": no_ops,
    }


def _metadata_from_replay(replay: Mapping[str, object]) -> Dict[str, dict]:
    metadata = {}
    for proposal_id, record in replay["proposals"].items():
        route_event = record.get("route", {})
        fallback_event = record.get("route_fallback", {})
        decision_event = record.get("decision", {})
        propose_event = record.get("propose", {})
        fields = _route_fields(route_event)
        route_values = _group_values(fields)
        decision = _text(fields.get("decision"))
        reason_codes = _string_list(fields.get("reason_codes"))
        if fallback_event:
            fallback_reasons = _string_list(fallback_event.get("reason_codes"))
            reason_codes = list(dict.fromkeys(reason_codes + fallback_reasons))

        decision_action = _text(decision_event.get("action"))
        decision_by = _text(decision_event.get("by"))
        auto_approved = (
            decision == "auto_approve"
            and decision_action == "approve"
            and decision_by.startswith("policy:")
        )
        status = {"approve": "approved", "reject": "rejected"}.get(decision_action, "pending")

        if decision == "queue" or (fallback_event and status == "pending"):
            route = "queued"
        elif decision == "auto_approve" and auto_approved:
            route = "auto_approved"
        elif decision == "auto_approve" and status == "approved":
            route = "approved"
        elif decision == "auto_approve":
            route = "auto_approve_pending"
        else:
            route = LEGACY_UNKNOWN

        declaration = _nested_mapping(fields.get("input_snapshot"), "declaration")
        relations = _nested_mapping(declaration, "relations")
        eligible_route = (_text(fields["eligible_assessment"].get("decision"))
                          or _text(route_event.get("eligible_route")))
        declaration_id = (
            _text(declaration.get("id"))
            or _text(propose_event.get("declaration"))
            or _text(decision_event.get("declaration"))
        )

        latest = record["latest"]
        metadata[str(proposal_id)] = {
            "proposal_id": str(proposal_id),
            "route": route,
            "decision": decision or LEGACY_UNKNOWN,
            "rule": route_values["rule"],
            "policy_hash": route_values["policy_hash"],
            "assessment_hash": fields["assessment_hash"],
            "content_hash": _text(fields.get("content_hash")),
            "kind": route_values["kind"],
            "runtime_role": route_values["runtime_role"],
            "client": route_values["client"],
            "evidence_verifier": route_values["evidence_verifier"],
            "reason_codes": reason_codes,
            "eligible_route": eligible_route,
            "sampled_to_queue": "sampled_to_queue" in reason_codes,
            "status": status,
            "auto_approved": auto_approved,
            "declaration_id": declaration_id,
            "supersedes": _string_list(relations.get("supersedes")),
            "revision_of": _string_list(relations.get("revision_of")),
            "proposed_at": _text(propose_event.get("ts")),
            "approved_at": (
                _text(decision_event.get("ts"))
                if decision_action == "approve" else ""),
            "rejected_at": (
                _text(decision_event.get("ts"))
                if decision_action == "reject" else ""),
            "decided_by": decision_by,
            **_post_review_summary(record["post_reviews"]),
            "latest_activity_ts": _text(latest["entry"].get("ts")),
            "no_op_count": 0,
            "_latest_index": latest["index"],
        }

    for wrapped in replay["no_ops"]:
        proposal_id = _text(wrapped["entry"].get("proposal_id"))
        if proposal_id in metadata:
            metadata[proposal_id]["no_op_count"] += 1
    return metadata


def _route_fields(event: Mapping[str, object]) -> dict:
    assessment = event.get("assessment")
    if not isinstance(assessment, Mapping):
        assessment = event
    fields = {
        key: _text(assessment.get(key)) or _text(event.get(key))
        for key in ("decision", "rule", "policy_hash", "content_hash", "assessment_hash")
    }
    fields["reason_codes"] = assessment.get("reason_codes", event.get("reason_codes", []))
    fields["input_snapshot"] = assessment.get("input_snapshot", event.get("input_snapshot"))
    fields["eligible_assessment"] = _nested_mapping(event, "eligible_assessment")
    return fields


def _group_values(fields: Mapping[str, object]) -> dict:
    snapshot = fields.get("input_snapshot")
    declaration = _nested_mapping(snapshot, "declaration")
    context = _nested_mapping(snapshot, "context")
    evidence = _nested_mapping(context, "evidence")
    values = {
        "kind": declaration.get("kind"), "runtime_role": declaration.get("runtime_role"),
        "rule": fields.get("rule"), "client": context.get("client"),
        "policy_hash": fields.get("policy_hash"), "evidence_verifier": evidence.get("verifier"),
    }
    return {key: _text(value) or LEGACY_UNKNOWN for key, value in values.items()}


def _post_review_summary(events: Sequence[Mapping[str, object]]) -> dict:
    verdicts = [_text(event.get("verdict")) for event in events]
    if any(verdict not in POST_REVIEW_VERDICTS for verdict in verdicts):
        raise ValueError("post_review audit verdict must be 'confirm' or 'flag'")
    latest = events[-1] if events else {}
    changes = sum(
        1 for previous, current in zip(verdicts, verdicts[1:])
        if previous != current)
    return {
        "post_review_verdict": verdicts[-1] if verdicts else "",
        "post_review_reason": _text(latest.get("reason")),
        "post_review_by": _text(latest.get("by")),
        "post_review_ts": _text(latest.get("ts")),
        "post_review_assessment_hash": _text(latest.get("assessment_hash")),
        "post_review_events": len(verdicts),
        "post_review_changes": changes,
    }


def _digest_cursor(
    wrapped_entries: Sequence[Mapping[str, object]],
    explicit_since: Optional[str],
) -> dict:
    if explicit_since is not None:
        stamp = _single_line(explicit_since, "since", allow_empty=False)
        source, index = "explicit", None
        parsed = _parse_timestamp(stamp, "since")
    else:
        stamp, source, index, parsed = "", "beginning", None, None
        for wrapped in reversed(wrapped_entries):
            event = wrapped["entry"]
            if _text(event.get("action")) == "digest":
                stamp, source, index = _text(event.get("ts")), "last_digest", wrapped["index"]
                parsed = _parse_timestamp(stamp, "digest.ts")
                break
    return {"since": stamp, "source": source, "datetime": parsed, "index": index}


def _digest_item(item: Mapping[str, object], cursor: Mapping[str, object]) -> dict:
    wrapped = {
        "index": int(item.get("_latest_index", -1)),
        "entry": {"ts": _digest_relevant_ts(item)},
    }
    fields = (
        "proposal_id", "declaration_id", "status", "route", "rule", "kind", "runtime_role",
        "client", "policy_hash", "assessment_hash", "reason_codes", "post_review_verdict",
        "post_review_changes",
    )
    result = {key: item[key] for key in fields}
    result["reason_codes"] = copy.deepcopy(result["reason_codes"])
    result["new_since"] = _is_recent(wrapped, cursor)
    return result


def _digest_relevant_ts(item: Mapping[str, object]) -> str:
    return (
        _text(item.get("post_review_ts"))
        or _text(item.get("approved_at"))
        or _text(item.get("latest_activity_ts"))
        or _text(item.get("proposed_at"))
    )


def _is_recent(
    wrapped: Mapping[str, object],
    cursor: Mapping[str, object],
) -> bool:
    source = cursor["source"]
    if source == "beginning":
        return True
    if source == "last_digest":
        return int(wrapped.get("index", -1)) > int(cursor["index"])
    event = wrapped["entry"]
    stamp = _text(event.get("ts"))
    if not stamp:
        return False
    return _parse_timestamp(stamp, "audit ts") >= cursor["datetime"]


def _sort_digest_items(items: List[dict]) -> None:
    items.sort(key=lambda item: (
        _text(item.get("flagged_at")),
        _text(item.get("proposal_id")),
    ))


def _public_metadata(item: Mapping[str, object]) -> dict:
    return copy.deepcopy({
        key: value for key, value in item.items()
        if not key.startswith("_")
    })


def _add_rates(metrics: dict) -> None:
    reviewed = (
        metrics["post_review_confirmed"]
        + metrics["post_review_flagged"])
    metrics["confirmation_rate"] = (
        metrics["post_review_confirmed"] / reviewed if reviewed else 0.0)
    metrics["flag_rate"] = (
        metrics["post_review_flagged"] / reviewed if reviewed else 0.0)


def _nested_mapping(value: object, key: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        return {}
    nested = value.get(key)
    return nested if isinstance(nested, Mapping) else {}


def _string_list(value: object) -> List[str]:
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, (list, tuple)):
        return []
    return [_text(item) for item in value if _text(item)]


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _single_line(value: object, name: str, *, allow_empty: bool) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    clean = value.strip()
    if not allow_empty and not clean:
        raise ValueError(f"{name} must not be empty")
    if "\n" in clean or "\r" in clean:
        raise ValueError(f"{name} must be a single line")
    return clean


def _parse_timestamp(value: str, name: str) -> _dt.datetime:
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        stamp = _dt.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO-8601 timestamp") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_dt.timezone.utc)
    return stamp.astimezone(_dt.timezone.utc)


__all__ = [
    "proposal_review_metadata",
    "record_post_review",
    "review_digest",
    "review_stats",
]
