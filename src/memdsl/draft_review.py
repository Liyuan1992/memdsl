"""Bridge an immutable private draft head to ordinary, human-gated proposals.

For trusted local callers with full workspace access. No mutation is possible
through inspection. Each slot must be reviewable independently on the base.
"""

from collections import Counter
from typing import Sequence

from memdsl._wire import digest_json
from memdsl.compiler import compile_workspace
from memdsl.drafts import DraftStore
from memdsl.linter import lint
from memdsl.model import Declaration, Workspace
from memdsl.parser import parse_text
from memdsl.policy import declaration_content_hash
from memdsl.review import (
    ReviewStore, _draft_paths_hash, _normalized_workspace_paths, _proposal_source,
    _validation_workspace, workspace_fingerprint,
)
from memdsl.schema import _parse_date
from memdsl.view import resolve_view


def _issues(compiled):
    return Counter(
        (d.code, d.decl_id) for d in lint(compiled)
        if d.severity == "error" or d.code in {
            "supersedes_fork", "revision_cycle", "missing_evidence",
        }
    )


def _active(view):
    # Legacy views retain expired assertions for compatibility. A draft
    # revision must actually be usable by a current reader.
    return {
        d.id for d in view.authoritative if d.status == "active"
        and not ((until := _parse_date(d._lifecycle_field("valid_until")))
                 and until < view.context.as_of)
    }


def inspect_draft(
    drafts: DraftStore, head: str, paths: Sequence[str], review: ReviewStore,
) -> dict:
    """Report blockers and dependent IDs without submitting or approving anything."""
    report, _ = _inspect_head(drafts, head, _normalized_workspace_paths(paths), review)
    return report


def _inspect_head(drafts, head, paths, review):
    base = drafts.fingerprint(head)
    if workspace_fingerprint(paths) != base:
        raise ValueError("workspace changed since draft start")
    slots = drafts.read(head)
    ws = Workspace.load(paths)
    report, premises = _inspect_slots(ws, slots, review)
    if workspace_fingerprint(paths) != base:
        raise ValueError("workspace changed during draft inspection")
    return {"head": head, "workspace_fingerprint": base, **report}, premises


def _premises_hash(compiled, key):
    """Bind direct references and the transitive dependencies they rely on."""
    pending, seen = [key], {}
    while pending:
        current = pending.pop()
        for edge in compiled.outgoing.get(current, ()):
            target = edge.target_id
            if current != key and edge.relation != "depends_on":
                continue
            if target and target not in seen:
                seen[target] = declaration_content_hash(compiled.resolved_by_id[target])
                pending.append(target)
    return digest_json(seen)


def _inspect_slots(ws, slots, review, *, destination=None):
    """Use the same checks at preview and under the approval lock."""
    slots = {slot: _proposal_source(source) for slot, source in slots.items()}
    original = compile_workspace(ws)
    before = resolve_view(original)
    active = _active(before)
    issues = _issues(original)
    blockers, ids, impacts, premises = set(), {}, set(), {}
    if before.blocked:
        blockers.add("workspace_blocked")
    for slot, source in sorted(slots.items()):
        validation = review.validate(ws, source)
        if not validation.ok:
            blockers.update(e["code"] for e in validation.errors)
        elif (doc := parse_text(source, file="<draft>.mem")).module_statements or doc.use_statements:
            # Appending a file-level directive affects other declarations
            # in that file, outside the independent slot review contract.
            blockers.add("file_directive")
        elif not isinstance(validation.declaration, Declaration):
            blockers.add("declaration_required")
        elif validation.declaration_id in ids.values():
            blockers.add("duplicate_id")
        elif validation.declaration_id in original.occurrences_by_id:
            blockers.add("existing_id")
        else:
            ids[slot] = validation.declaration_id
    if not blockers:
        # Inspect the whole result together. Two independently valid drafts
        # can retire the same ID, including by different short references.
        if destination is not None:
            path, current = destination
            ws = _validation_workspace(ws, replacing=path)
            ws.add_document(parse_text(current + "\n" + slots["proposed"], file=path))
        else:
            ws = _validation_workspace(ws)
            for number, slot in enumerate(sorted(slots)):
                ws.add_document(parse_text(slots[slot], file=f"<draft-{number}>.mem"))
        combined = compile_workspace(ws)
        after = resolve_view(combined)
        if after.blocked:
            blockers.add("workspace_blocked")
        blockers.update(code for code, _ in (_issues(combined) - issues))
        now = _active(after)
        retired = {}
        proposed = set(ids.values())
        for key in proposed:
            decl = combined.resolved_by_id.get(key)
            if decl is None or (decl.status == "active" and key not in now):
                blockers.add("unavailable_declaration")
            for edge in combined.outgoing.get(key, ()):
                target = edge.target_id
                if edge.status != "resolved" or target not in original.resolved_by_id:
                    blockers.add("unstable_reference")
                elif edge.relation == "supersedes":
                    if target in retired and retired[target] != key:
                        blockers.add("competing_revisions")
                    if target not in active:
                        blockers.add("inactive_target")
                    if key not in now or target in now:
                        blockers.add("ineffective_revision")
                    else:
                        retired[target] = key
                elif edge.relation == "conflicts_with" and target in active:
                    blockers.add("explicit_conflict")
                elif edge.relation == "depends_on" and target not in active:
                    blockers.add("inactive_dependency")
            for edge in combined.incoming.get(key, ()):
                if edge.source_id in active and edge.relation == "conflicts_with":
                    blockers.add("explicit_conflict")
        pending = list(proposed)
        visited = set()
        while pending:
            key = pending.pop()
            if key in visited:
                continue
            visited.add(key)
            for edge in combined.outgoing.get(key, ()):
                if edge.relation != "depends_on":
                    continue
                if edge.status != "resolved" or edge.target_id not in now:
                    blockers.add("inactive_dependency")
                else:
                    pending.append(edge.target_id)
        if active - now - retired.keys():
            blockers.add("unexpected_loss")
        if (now - active) - proposed:
            blockers.add("unexpected_activation")
        # Expose transitive impact for a reviewer. Never silently rewrite
        # dependents or infer that a retired premise has a usable replacement.
        todo = list(retired)
        while todo:
            for edge in combined.incoming.get(todo.pop(), ()):
                key = edge.source_id
                if edge.relation != "depends_on" or key in retired or key in impacts:
                    continue
                if key in proposed:
                    blockers.add("retired_dependency")
                if key in proposed or key in active:
                    impacts.add(key)
                    todo.append(key)
        if not blockers:
            premises = {slot: _premises_hash(combined, key) for slot, key in ids.items()}
    return {"declarations": ids, "blockers": sorted(blockers),
            "review_dependents": sorted(impacts)}, premises


def _approval_blockers(review, ws, source, target, current, binding):
    report, premises = _inspect_slots(
        ws, {"proposed": source}, review, destination=(target, current))
    if not report["blockers"] and premises["proposed"] != binding["premises_hash"]:
        return ["changed_draft_premises"]
    return report["blockers"]


def stage_draft(
    drafts: DraftStore, head: str, paths: Sequence[str], review: ReviewStore,
) -> dict:
    """Queue only. A concurrent change can stop a batch after earlier slots.

    Callers can retry the same head using ReviewStore's duplicate handling.
    Each proposal still needs its own review and fresh approval fingerprint.
    """
    paths = _normalized_workspace_paths(paths)
    report, premises = _inspect_head(drafts, head, paths, review)
    if report["blockers"]:
        raise ValueError("draft blocked: " + ", ".join(report["blockers"]))
    results = {}
    for slot, source in sorted(drafts.read(head).items()):
        if workspace_fingerprint(paths) != report["workspace_fingerprint"]:
            raise ValueError("workspace changed during draft submission")
        source = _proposal_source(source)
        binding = {
            "head": head, "slot_hash": digest_json(slot),
            "source_hash": digest_json(source), "premises_hash": premises[slot],
            "workspace_fingerprint": report["workspace_fingerprint"],
            "paths_hash": _draft_paths_hash(paths),
        }
        results[slot] = review._submit_without_policy(
            Workspace.load(paths), source, client="draft_review", workspace_paths=paths,
            write_auto_granted=False, draft_binding=binding,
            reason=f"Draft {head} on {report['workspace_fingerprint']}",
        )
    return {**report, "submissions": results}
