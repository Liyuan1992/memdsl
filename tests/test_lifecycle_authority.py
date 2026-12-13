"""Synthetic, cross-domain checks for scoped authority and dependency chains."""

import datetime as dt

import pytest

from memdsl.compiler import compile_workspace
from memdsl.compliance import (
    applicable_boundaries, applicable_constraints, applicable_constraints_from,
    check_compliance, execute_confirmed_constraints,
)
from memdsl.linter import lint
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.serving import build_resolved_check
from memdsl.view import ViewContext, resolve_view


PROOF = 'evidence { source: example quote: "Fictional scenario." }'
EXPIRED = 'valid_until: " 2000-02-29 "'
PRIVATE = 'access_policy { readers: [curator] }'


def workspace(*entries, mode="strict"):
    source = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    source.add_document(parse_text("\n".join(entries), file="example.mem"))
    return source


def guard(name, fields="", scope="global"):
    return f'''boundary {name} {{
        rule: "Book a numbered seat." scope: {scope} force: hard
        exceptions: [walkin] guard {{ deny_any: [unassigned] }}
        {fields} {PROOF}
    }}'''


def memory(kind, name, fields=""):
    return f'{kind} {name} {{ claim: "Garden {name}" {fields} {PROOF} }}'


def confirmed(source, candidate):
    return execute_confirmed_constraints(source, "reserve", candidate, constraint_ids=[])


@pytest.mark.parametrize("mode", ["quarantine", "strict"])
@pytest.mark.parametrize("fields", [EXPIRED, PRIVATE, "supports: absent"])
def test_workspace_compiled_and_view_agree_on_unavailable_guards(mode, fields):
    source = workspace(guard("restricted", fields), mode=mode)
    compiled = compile_workspace(source)
    view = resolve_view(compiled)
    for value in (source, compiled, view):
        assert not applicable_constraints(value, "reserve", "unassigned")
        for pack in (check_compliance(value, "reserve", "unassigned"),
                     confirmed(value, "unassigned")):
            assert pack.verdict == "needs_review"
            assert not pack.evaluated and not pack.applicable_must
            assert len(pack.unknowns) == 1 and "id" not in pack.unknowns[0]
            assert "restricted" not in pack.render_json() + pack.render_text()


def test_unavailable_rules_do_not_erase_known_blocks_or_publish_private_counts():
    responses = []
    for count in (1, 3):
        ws = workspace(guard("tickets"), *(guard(f"private{i}", PRIVATE) for i in range(count)))
        pack = check_compliance(ws, "reserve", "unassigned")
        assert pack.verdict == "block"
        assert [v["id"] for v in pack.violations] == ["boundary:tickets"]
        assert len(pack.unknowns) == 1
        responses.append(pack.as_dict())
    assert responses[0] == responses[1]


def test_blocked_workspace_cannot_execute_or_clear_a_decision():
    ws = workspace(guard("duplicate"), guard("duplicate"))
    for value in (ws, resolve_view(ws)):
        pack = check_compliance(value, "reserve", "numbered")
        assert pack.verdict == "needs_review" and not pack.evaluated


@pytest.mark.parametrize("mode", ["quarantine", "strict"])
def test_expired_correction_does_not_revive_a_rule_or_silently_allow(mode):
    prior = guard("prior")
    # The last editor narrowed scope. Even if the task cannot match the
    # short-lived correction, the earlier global now lacks a live successor.
    latest = guard("latest", "supersedes: prior " + EXPIRED, scope="theatre")
    view = resolve_view(workspace(prior, latest, mode=mode))
    assert not view.authoritative
    assert view.reasons_for(view.compiled.resolved_by_id["boundary:prior"]) == (
        "superseded", "successor_expired")
    assert check_compliance(view, "reserve", "blue").verdict == "needs_review"
    assert confirmed(view, "blue").verdict == "needs_review"
    assert build_resolved_check(view, "reserve", "blue")["status"] == "needs_review"

    replacement = guard("replacement", "supersedes: latest")
    for records in ((prior, latest, replacement), (replacement, latest, prior)):
        updated = resolve_view(workspace(*records, mode=mode))
        assert [d.id for d in updated.authoritative] == ["boundary:replacement"]
        assert confirmed(updated, "numbered").verdict == "allow"
        assert check_compliance(updated, "reserve", "unassigned").verdict == "block"


def test_expiry_scope_and_lifecycle_do_not_manufacture_obligations():
    ws = workspace(
        guard("old", EXPIRED, scope="theatre"),
        *(guard(status, f"status: {status} {EXPIRED}")
          for status in ("retracted", "superseded", "archived", "candidate")))
    assert check_compliance(ws, "reserve", "blue").verdict == "allow"
    assert confirmed(ws, "blue").verdict == "allow"
    assert check_compliance(ws, "reserve", "blue", scope="theatre").verdict == "needs_review"
    # Report retains the v1 lifecycle contract even after a date elapses.
    report = workspace(guard("dates", EXPIRED), mode="report")
    assert check_compliance(report, "reserve", "unassigned").verdict == "block"


@pytest.mark.parametrize("entry", [
    memory("state", "stock", "as_of: 2000-02-29 " + EXPIRED),
    memory("fact", "delivery", "as_of: 2000-02-29 " + EXPIRED),
    guard("limit", "lifecycle { as_of: 2000-02-29 " + EXPIRED + " }"),
])
def test_time_boundaries_match_lint_without_treating_as_of_as_a_start_date(entry):
    compiled = compile_workspace(workspace(entry))
    for offset in (-1, 0, 1):
        day = dt.date(2000, 2, 29) + dt.timedelta(days=offset)
        view = resolve_view(compiled, ViewContext(
            compiled.source_fingerprint, day, enforcement_mode="strict"))
        assert bool(view.authoritative) == (offset <= 0)
        assert any(d.code.startswith("stale_") for d in lint(compiled, today=day)) == (offset > 0)
        if entry.startswith("boundary"):
            expected = "block" if offset <= 0 else "needs_review"
            assert confirmed(view, "unassigned").verdict == expected


@pytest.mark.parametrize("mode", ["report", "quarantine", "strict"])
def test_dependency_frontier_is_deduplicated_cycle_safe_and_does_not_disclose(mode):
    view = resolve_view(workspace(
        memory("fact", "old", "status: retracted"),
        memory("fact", "absent", "status: archived"),
        memory("fact", "draft", "status: candidate depends_on: absent"),
        memory("fact", "private", PRIVATE + " depends_on: absent"),
        memory("state", "weather", "depends_on: [stock, old, private]"),
        memory("state", "stock", "depends_on: [weather, old, draft]"),
        guard("event", "depends_on: [weather, stock]"), mode=mode))
    assert view.inactive_dependencies("boundary:event") == ("fact:old",)
    assert view.inactive_dependencies("fact:private") == ()
    assert view.inactive_dependencies("fact:missing") == ()
    for pack in (confirmed(view, "numbered"), check_compliance(view, "reserve", "numbered")):
        assert pack.verdict == "needs_review"
        assert "private" not in pack.render_json() and "absent" not in pack.render_json()
    assert confirmed(view, "unassigned").verdict == "block"
    waived = check_compliance(view, "reserve", "unassigned", exceptions=["walkin"])
    assert waived.verdict == "needs_review" and not waived.exceptions_applied


@pytest.mark.parametrize("fields,expected", [
    ("status: active", "allow"), ("status: candidate", "needs_review"),
    ("status: retracted", "needs_review"), (PRIVATE, "needs_review"),
    (EXPIRED, "needs_review"), ("supports: absent", "needs_review"),
])
def test_dependency_risk_applies_only_to_the_connected_rule(fields, expected):
    view = resolve_view(workspace(
        memory("fact", "basis", fields),
        memory("fact", "policy", "depends_on: basis"),
        guard("ticket", "depends_on: policy", scope="theatre"),
        guard("seating", scope="train")))
    assert check_compliance(view, "reserve", "blue", scope="theatre").verdict == expected
    assert check_compliance(view, "reserve", "blue", scope="train").verdict == "allow"


@pytest.mark.parametrize("mode", ["quarantine", "strict"])
@pytest.mark.parametrize("remaining", [0, 1, 2])
def test_expired_leaf_cannot_choose_between_two_live_branches_or_revive_the_base(mode, remaining):
    entries = [memory("fact", "root"), memory("state", "ended", "supersedes: root " + EXPIRED)]
    entries.extend(memory("fact", f"fresh{i}", "supersedes: root") for i in range(remaining))
    if remaining == 0:
        entries.append(memory("fact", "closed", "supersedes: root " + EXPIRED))
    for ordered in (entries, reversed(entries)):
        view = resolve_view(workspace(*ordered, mode=mode))
        assert "supersedes_fork" in {d.code for d in lint(view.compiled)}
        if remaining > 1:
            assert "supersedes_fork" in {d.code for d in view.diagnostics}
            assert all(view.lane_for(view.compiled.resolved_by_id[f"fact:fresh{i}"]) == "quarantined"
                       for i in range(remaining))
        else:
            assert "expired_supersedes_fork" in {d.code for d in view.diagnostics}
            assert not view.quarantined
            assert [d.id for d in view.authoritative] == (["fact:fresh0"] if remaining else [])
            assert view.lane_for(view.compiled.resolved_by_id["state:ended"]) == "excluded"


def test_expired_alternative_does_not_grant_permission():
    view = resolve_view(workspace(guard("old"), guard("fresh", "supersedes: old"),
                                  guard("ended", "supersedes: old " + EXPIRED)))
    assert [d.id for d in view.authoritative] == ["boundary:fresh"]
    assert confirmed(view, "blue").verdict == "needs_review"
    assert confirmed(view, "unassigned").verdict == "block"


@pytest.mark.parametrize("scope", ["", " ", " theatre", "theatre\u3000", [], False, 0])
def test_malformed_scope_cannot_bypass_an_applicable_check(scope):
    ws = workspace(guard("seats", scope="theatre"))
    view = resolve_view(ws)
    assert check_compliance(ws, "reserve", "unassigned", scope="theatre").verdict == "block"
    assert check_compliance(ws, "reserve", "blue", scope=None).verdict == "allow"
    for call in (applicable_boundaries, applicable_constraints, check_compliance):
        with pytest.raises(ValueError, match="scope"):
            call(view, "reserve", "unassigned", scope=scope)
    with pytest.raises(ValueError, match="scope"):
        applicable_constraints_from(view.authoritative, "reserve", "unassigned", scope=scope)
    with pytest.raises(ValueError, match="scope"):
        execute_confirmed_constraints(view, "reserve", "unassigned", scope=scope,
                                      constraint_ids=["boundary:seats"])


@pytest.mark.parametrize("relation", ["depends_on", "supersedes"])
def test_long_histories_preserve_the_unavailable_premise_without_recursion(relation):
    length = 1200
    links = [
        memory("fact", f"step{i}", f"{relation}: step{i - 1}")
        for i in range(1, length)
    ]
    if relation == "depends_on":
        view = resolve_view(workspace(memory("fact", "step0", EXPIRED), *links,
                                      guard("final", f"depends_on: step{length - 1}")))
        assert view.inactive_dependencies("boundary:final") == ("fact:step0",)
    else:
        view = resolve_view(workspace(guard("step0"), *links,
                                      memory("fact", "final", f"supersedes: step{length - 1} {EXPIRED}")))
        assert not view.authoritative
        assert len(list(view._expiry_gaps())) == length + 1
    assert confirmed(view, "blue").verdict == "needs_review"
