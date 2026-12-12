"""Opt-in execution against explicitly confirmed, fictional constraints."""

import copy
import datetime as dt
import itertools
import json

import pytest

from memdsl.compiler import compile_workspace
from memdsl.compliance import check_compliance, execute_confirmed_constraints
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.view import ViewContext, resolve_view


def rule(name, *, scope="layout", guard='deny_any: ["striped"]', extra="",
         status="active", waived="[]"):
    guard_block = f"guard {{ {guard} }}" if guard else ""
    return f'''boundary {name} {{
      rule: "Synthetic {name} rule."
      force: hard
      scope: {scope}
      status: {status}
      exceptions: {waived}
      {guard_block}
      {extra}
      evidence {{ source: synthetic quote: "Sample for {name}." }}
    }}'''


def workspace(*records, mode="report"):
    ws = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    ws.add_document(parse_text("\n".join(records), file="synthetic.mem"))
    return ws


def test_confirmed_execution_has_full_guard_and_citation_parity():
    ws = workspace(
        rule("required", scope="global", guard='require_regex: ["tile-[0-9]"]'),
        rule("printed", waived="[editor]", guard='''
            when_any: ["print"] deny_any: ["striped"] deny_regex: ["uv[0-9]"]
            require_any: ["white", "ochre"]'''),
        rule("manual", guard=None, waived="[editor]"),
    )
    view = resolve_view(ws)
    for trigger, content, waiver, channel in itertools.product(
        ("preview", "PRINT"),
        ("blank", "white tile-3", "STRIPED tile-3", "ochre UV8", "PRINT white"),
        ([], ["editor"], ["unlisted"]),
        (None, "layout"),
    ):
        expected = check_compliance(
            view, trigger, content, scope=channel, exceptions=waiver)
        requested = [item.id for item in expected.applicable_must if item.scope != "global"]
        result = execute_confirmed_constraints(
            view, trigger, content, constraint_ids=reversed(requested),
            scope=channel, asserted_exceptions=waiver)
        assert result.as_dict() == expected.as_dict()
        assert result.render_text() == expected.render_text()


def test_confirmed_ids_are_request_scoped_and_globals_cannot_be_omitted():
    ws = workspace(rule("left", extra="subject: Atlas"), rule("right", scope="tools"),
                   rule("common", scope="global", guard='deny_any: ["rough"]'))
    fields = copy.deepcopy([item.fields for item in ws.declarations])
    for ordered in itertools.permutations(["boundary:right", "boundary:left", "boundary:right"]):
        pack = execute_confirmed_constraints(
            ws, "make diagram", "STRIPED", constraint_ids=ordered, scope="other")
        assert [item.id for item in pack.applicable_must] == [
            "boundary:common", "boundary:left", "boundary:right"]
        assert [item["id"] for item in pack.violations] == ["boundary:left", "boundary:right"]
        assert all(item["file"] == "synthetic.mem" and item["line"] > 0
                   and item["evidence"]["source"] == "synthetic" for item in pack.violations)
    pack = execute_confirmed_constraints(
        ws, "left right", "striped", subject="Atlas", scope="tools", constraint_ids=[])
    assert (pack.scope, pack.subject, pack.verdict) == ("tools", "Atlas", "allow")
    assert [item.id for item in pack.applicable_must] == ["boundary:common"]
    assert execute_confirmed_constraints(ws, "", "rough", constraint_ids=[]).verdict == "block"
    assert [item.fields for item in ws.declarations] == fields


def test_confirmed_does_not_override_trigger_and_waiver_is_request_scoped():
    ws = workspace(rule("drawing", guard='when_any: ["ink"] deny_any: ["striped"]',
                        waived="[editor]"))
    cases = itertools.product((True, False), (True, False), (True, False))
    for triggered, denied, waived in cases:
        task = "ink" if triggered else "paper"
        candidate = "striped" if denied else "clear"
        exceptions = ["editor", "editor", "unknown"] if waived else ["unknown"]
        pack = execute_confirmed_constraints(
            ws, task, candidate, constraint_ids=["boundary:drawing"],
            asserted_exceptions=exceptions)
        blocked = triggered and denied and not waived
        assert pack.verdict == ("block" if blocked else "allow")
        assert bool(pack.exceptions_applied) == (triggered and waived)
        assert bool(pack.violations) == blocked
        assert pack.asserted_exceptions == sorted(set(exceptions))
        assert (pack.evaluated[0]["status"] == "not_triggered") == (not triggered)
    for malformed in ("editor", ["editor", 5]):
        with pytest.raises(ValueError, match="asserted_exceptions"):
            execute_confirmed_constraints(
                ws, "ink", "striped", constraint_ids=["boundary:drawing"],
                asserted_exceptions=malformed)


def test_explicit_ids_are_unique_authoritative_constraint_ids():
    ws = workspace(rule("same"), rule("same", status="candidate"),
                   rule("draft", status="candidate"), rule("retired", status="retracted"),
                   rule("old"), rule("new", extra="relations { supersedes: old }"),
                   'fact palette { claim: "Blue." evidence { source: synthetic quote: "B." } }')
    view = resolve_view(ws)
    errors = set()
    for value in (["boundary:same"], ["boundary:draft"], ["boundary:old"],
                  ["boundary:retired"], ["fact:palette"], ["new"], ["boundary:absent"],
                  ["boundary:new", "boundary:absent"], "boundary:new", None, [2], [""]):
        with pytest.raises(ValueError) as error:
            execute_confirmed_constraints(view, "x", "y", constraint_ids=value)
        errors.add(str(error.value))
    assert errors == {"Confirmed constraints are unavailable for this request."}
    blocked = resolve_view(workspace(rule("twice"), rule("twice"), mode="quarantine"))
    assert blocked.blocked
    with pytest.raises(ValueError) as caught:
        execute_confirmed_constraints(blocked, "x", "y", constraint_ids=[])
    assert str(caught.value) in errors


@pytest.mark.parametrize("mode", ["report", "quarantine", "strict"])
def test_unavailable_globals_are_anonymous_and_visible_block_wins(mode):
    records = [rule("visible", scope="global", guard='deny_any: ["round"]')]
    anonymous_responses = []
    for count in (1, 2):
        records.append(rule(f"protected{count}", scope="global",
                            extra="access_policy { readers: [reviewer] }"))
        compiled = compile_workspace(workspace(*records, mode=mode))

        def request_view(trusted):
            return resolve_view(compiled, ViewContext(
                compiled.source_fingerprint, dt.date(2025, 1, 1),
                principal="reviewer", principal_trusted=trusted, enforcement_mode=mode))

        view = request_view(False)
        for candidate, verdict in (("paper", "needs_review"), ("round", "block")):
            pack = execute_confirmed_constraints(view, "task", candidate, constraint_ids=[])
            assert pack.verdict == verdict
            assert [item.id for item in pack.applicable_must] == ["boundary:visible"]
            assert pack.unknowns == [{"reason": "A mandatory constraint could not be evaluated."}]
            assert "protected" not in pack.render_text() + pack.render_json()
        anonymous_responses.append(pack.as_dict())
        for refused in ("boundary:protected1", "boundary:absent"):
            with pytest.raises(ValueError) as error:
                execute_confirmed_constraints(view, "task", "round", constraint_ids=[refused])
            assert str(error.value) == "Confirmed constraints are unavailable for this request."
        trusted = execute_confirmed_constraints(request_view(True), "task", "striped",
                                               constraint_ids=["boundary:protected1"])
        assert len(trusted.violations) == count
        assert trusted.unknowns == []
    assert anonymous_responses[0] == anonymous_responses[1]


def test_quarantined_and_expired_rules_cannot_be_confirmed():
    unknown = rule("unsound", scope="global", extra="relations { supports: missing }")
    expired = rule("elapsed", extra='lifecycle { status: active valid_until: "2015-01-01" }')
    compiled = compile_workspace(workspace(unknown, expired, mode="quarantine"))
    view = resolve_view(compiled, ViewContext(
        compiled.source_fingerprint, dt.date(2025, 1, 1), enforcement_mode="quarantine"))
    assert [item.id for item in view.quarantined] == ["boundary:unsound"]
    assert [item.id for item in view.excluded] == ["boundary:elapsed"]
    incomplete = execute_confirmed_constraints(view, "task", "clear", constraint_ids=[])
    assert incomplete.verdict == "needs_review"
    assert "unsound" not in json.dumps(incomplete.as_dict())
    for refused in ("boundary:unsound", "boundary:elapsed"):
        with pytest.raises(ValueError):
            execute_confirmed_constraints(view, "task", "clear", constraint_ids=[refused])


def test_restricted_non_global_ids_and_duplicate_globals():
    ws = workspace(rule("sample", extra="access { readers: [reviewer] }"),
                   rule("dup", scope="global"), rule("dup"))
    for refused in ("boundary:sample", "boundary:missing", "boundary:dup"):
        with pytest.raises(ValueError) as error:
            execute_confirmed_constraints(ws, "task", "striped", constraint_ids=[refused])
        assert str(error.value) == "Confirmed constraints are unavailable for this request."
    pack = execute_confirmed_constraints(ws, "sample", "striped", constraint_ids=[])
    assert pack.verdict == "needs_review"
    assert pack.applicable_must == []
    assert pack.unknowns == [{"reason": "A mandatory constraint could not be evaluated."}]


def test_report_revision_visibility_preserves_a_mandatory_unknown():
    common = rule("visible", scope="global", guard='deny_any: ["round"]')
    previous = rule("original", scope="global")
    hidden = rule("revision", extra="relations { supersedes: original } "
                                    "access_policy { readers: [reviewer] }")
    ws = workspace(common, previous, hidden)
    for candidate, verdict in (("striped", "needs_review"), ("round", "block")):
        pack = execute_confirmed_constraints(ws, "task", candidate, constraint_ids=[])
        assert pack.verdict == verdict
        assert [item.id for item in pack.applicable_must] == ["boundary:visible"]
        assert "revision" not in pack.render_json()
    assert check_compliance(ws, "task", "striped").verdict == "allow"

    for mode in ("quarantine", "strict"):
        pack = execute_confirmed_constraints(
            workspace(common, previous, hidden, mode=mode), "task", "striped", constraint_ids=[])
        assert pack.verdict == "block"
        assert [item["id"] for item in pack.violations] == ["boundary:original"]
        assert pack.unknowns == []
    visible = rule("public", extra="relations { supersedes: original }")
    pack = execute_confirmed_constraints(workspace(common, previous, hidden, visible),
                                         "task", "striped", constraint_ids=[])
    assert pack.verdict == "allow"
    assert pack.unknowns == []
