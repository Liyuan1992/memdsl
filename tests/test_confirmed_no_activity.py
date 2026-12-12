"""A candidate-blind host may explicitly attest that the task requests no work."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from memdsl import compile_workspace, resolve_view
from memdsl.applicability import TaskIntent, check_record, record_worlds, replay_intent
from memdsl.cli import main


VERSION = "memdsl.confirmed_no_activity.v1"
TASK = "Mark the folio. All instructions have now been withdrawn."


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "rules.mem"
    path.write_text("""
        boundary general { rule: "Omit amber." scope: global force: hard status: active
          guard { deny_any: ["amber"] } evidence { source: fake quote: "Amber." } }
        boundary mark { rule: "Omit silver." scope: folios force: hard status: active
          guard { deny_any: ["silver"] } evidence { source: fake quote: "Silver." } }
    """, encoding="utf8")
    catalog = {"schema_version": "memdsl.intent_catalog.example.v1", "intents": [
        {"id": "mark", "domain": "folios", "action": "mark", "object": "folio", "rule_ids": ["boundary:mark"]}]}
    return path, resolve_view(compile_workspace(str(path))), catalog


def claim(view, catalog, worlds=((),), **kwargs):
    return record_worlds(view, TASK, catalog=catalog, worlds=worlds, schema_version=VERSION,
                         provenance="fictional host", **kwargs)


def test_explicit_confirmation_preserves_checks_and_repeated_cli_replay(setup, tmp_path, capsys):
    path, view, catalog = setup
    record = claim(view, catalog)
    assert record["worlds"] == [{"activities": [], "outside": False}]
    assert record["schema_version"] == VERSION and record["out_of_scope"] is False
    catalog_path, record_path = tmp_path / "catalog.json", tmp_path / "intent.json"
    catalog_path.write_text(json.dumps(catalog), encoding="utf8")
    record_path.write_text(json.dumps(record), encoding="utf8")
    for candidate, expected, code in [("silver", "allow", 0), ("amber", "block", 1), ("silver", "allow", 0)]:
        result = check_record(view, TASK, candidate, catalog=catalog, record=record)
        assert result["verdict"] == expected and result["intent_status"] == "resolved"
        assert result["intent_ids"] == [] and result["trace"]["possible_intent_ids"] == []
        assert result["selected_ids"] == ["boundary:general"] and result["possible_ids"] == []
        assert result["trace"]["route"] == "host_confirmed_no_activity"
        assert main(["check", str(path), "-t", TASK, "-c", candidate, "--intent-catalog", str(catalog_path),
                     "--intent-decision", str(record_path), "--json"]) == code
        assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize("obs", [TaskIntent(confirmed_rule_ids=("boundary:mark",)), TaskIntent(scopes=("folios",))])
def test_explicitly_applicable_rules_remain_mandatory(setup, obs):
    _, view, catalog = setup
    record = claim(view, catalog, observations=obs)
    result = check_record(view, TASK, "silver", catalog=catalog, observations=obs, record=record)
    assert result["intent_status"] == "resolved" and result["verdict"] == "block"
    assert result["execution"]["violations"] == ["boundary:mark"]


def test_hidden_constraint_remains_incomplete_and_redacted(setup):
    path, _, catalog = setup
    with path.open("a", encoding="utf8") as src:
        src.write('''boundary private_mark { rule: "Omit cobalt." scope: folios force: hard status: active
        access_policy { readers: [curator] } guard { deny_any: ["cobalt"] }
        evidence { source: fake quote: "A restricted folio rule." } }''')
    view = resolve_view(compile_workspace(str(path)))
    record = claim(view, catalog)
    for draft, expected in [("plain", "needs_review"), ("amber", "block")]:
        result = check_record(view, TASK, draft, catalog=catalog, record=record)
        assert result["verdict"] == expected and result["applicability_status"] == "incomplete"
        assert "unavailable_reference" in result["unresolved"] and "private_mark" not in json.dumps(result)


@pytest.mark.parametrize("worlds,flag", [
    ([], False), ([[], []], False), ([["mark"]], False), ([[], ["mark"]], False),
    ([{"activities": [], "outside": True}], False), ([[]], True),
])
def test_explicit_record_requires_a_single_empty_inside_world(setup, worlds, flag):
    _, view, catalog = setup
    with pytest.raises(ValueError):
        claim(view, catalog, worlds, out_of_scope=flag)


def test_binding_and_distinct_dispositions(setup):
    _, view, catalog = setup
    record = claim(view, catalog)
    legacy = record_worlds(view, TASK, catalog=catalog, worlds=[[]], provenance="fictional host")
    assert legacy["request_id"] != record["request_id"]
    for worlds, disposition in [([[]], "unclear"), ([{"activities": [], "outside": True}], "out_of_scope"),
                                ([[], ["mark"]], "unclear")]:
        old = record_worlds(view, TASK, catalog=catalog, worlds=worlds, provenance="fictional host")
        assert check_record(view, TASK, "plain", catalog=catalog, record=old)["intent_status"] == disposition
    changed_view = resolve_view(view.compiled, replace(view.context, as_of=view.context.as_of + timedelta(days=1)))
    for changed in ({"task": TASK + "."}, {"view": changed_view}, {"catalog": {**catalog, "revision": "other"}},
                    {"observations": TaskIntent(domain="unknown")}, {"record": {**legacy, "schema_version": VERSION}},
                    {"record": {**record, "provenance": "other"}}, {"record": {**record, "extra": True}}):
        args = dict(view=view, task=TASK, candidate="plain", catalog=catalog, record=record)
        with pytest.raises(ValueError):
            check_record(**{**args, **changed})
    interpreted = replay_intent(view, TASK, catalog=catalog, observations=TaskIntent(), record=record)
    with pytest.raises(ValueError):
        claim(view, catalog, observations=interpreted)
    with pytest.raises(ValueError):
        replace(interpreted, confirmed_intent_ids=("mark",))
