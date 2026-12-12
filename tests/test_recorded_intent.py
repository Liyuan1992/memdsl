"""A recorded interpretation applies to one observed task and authorized snapshot."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from memdsl import compile_workspace, resolve_view
from memdsl.applicability import TaskIntent, check_applicability
from memdsl.cli import main


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "semantic-check"
TASK = "Give the customer the document the usher tears at the door."


@pytest.fixture
def inputs():
    from memdsl.applicability import intent_request_id
    catalog = json.loads((EXAMPLE / "catalog.json").read_text(encoding="utf-8"))
    view = resolve_view(compile_workspace(str(EXAMPLE / "memory.mem")))
    observed = TaskIntent(domain="boxoffice")
    decision = {"confirmed_intent_ids": ["boxoffice.issue_pass"], "provenance": "fictional-review"}
    record = {"schema_version": "memdsl.intent_decision.v1", "decision": decision,
              "request_id": intent_request_id(view, TASK, catalog=catalog, observations=observed)}
    return view, catalog, observed, record


def test_cli_replays_the_same_intent_for_different_drafts(tmp_path, capsys, inputs):
    view, catalog, observed, record = inputs
    for name, data in (("context", {"domain": "boxoffice"}), ("decision", record)):
        (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")
    args = ["check", str(EXAMPLE / "memory.mem"), "-t", TASK, "--intent-catalog",
            str(EXAMPLE / "catalog.json"), "--intent-context", str(tmp_path / "context"),
            "--intent-decision", str(tmp_path / "decision"), "--json"]
    for text, assertions, code in (("SEAT 12", [], 0), ("Admit one", [], 1),
                                    ("Admit one", ["standing-event"], 0), ("VOID-PRINT", ["standing-event"], 1)):
        expected = check_applicability(view, TASK, text, catalog=catalog,
            intent=replace(observed, **record["decision"]), exceptions=assertions)
        flags = ["--exception", assertions[0]] if assertions else []
        assert main([*args, "-c", text, *flags]) == code
        assert json.loads(capsys.readouterr().out) == expected


def test_replay_binds_task_catalog_view_and_observed_context(inputs):
    from memdsl.applicability import replay_intent
    view, catalog, observed, record = inputs
    differing_catalog = dict(catalog, intents=list(reversed(catalog["intents"])))
    other_view = resolve_view(compile_workspace(str(EXAMPLE / "memory.mem")),
                              context=replace(view.context, as_of=view.context.as_of.replace(year=2020)))
    for v, task, c, obs in ((view, TASK + " Extra.", catalog, observed),
                             (view, TASK, differing_catalog, observed),
                             (other_view, TASK, catalog, observed),
                             (view, TASK, catalog, replace(observed, scopes=["wardrobe"]))):
        with pytest.raises(ValueError, match="different"):
            replay_intent(v, task, catalog=c, observations=obs, record=record)
    # Object member ordering has no effect on the request identity.
    result = replay_intent(view, TASK, catalog=dict(reversed(list(catalog.items()))),
                           observations=observed, record=record)
    assert result == replace(observed, **record["decision"])


def test_replay_rejects_a_new_reader_or_changed_source(tmp_path, inputs):
    from memdsl.applicability import replay_intent
    view, catalog, observed, record = inputs
    changed_source = tmp_path / "memory.mem"
    original = (EXAMPLE / "memory.mem").read_text(encoding="utf-8")
    assert "SEAT" in original
    changed_source.write_text(original.replace("SEAT", "ROW"), encoding="utf-8")
    source_view = resolve_view(compile_workspace(str(changed_source)))
    reader_view = resolve_view(view.compiled, replace(view.context, principal_trusted=True,
                                                       principal="fictional-steward"))
    for other in (source_view, reader_view):
        with pytest.raises(ValueError, match="different request or view"):
            replay_intent(other, TASK, catalog=catalog, observations=observed, record=record)


@pytest.mark.parametrize("change", [
    {"decision": {"uncertain": True, "provenance": "review", "exceptions": ["standing-event"]}},
    {"decision": {"confirmed_rule_ids": ["boundary:pass.seat"], "provenance": "review"}},
    {"decision": {"confirmed_memory_ids": ["fictional"], "provenance": "review"}},
    {"decision": {"out_of_scope": True, "provenance": ""}},
    {"decision": {"out_of_scope": 1, "provenance": "review"}},
    {"decision": {"provenance": "review"}},
    {"schema_version": "unknown"}, {"request_id": None}, {"unexpected": True},
])
def test_bad_record_cannot_supply_rules_waivers_or_empty_decisions(inputs, change):
    from memdsl.applicability import replay_intent
    view, catalog, observed, record = inputs
    with pytest.raises(ValueError):
        replay_intent(view, TASK, catalog=catalog, observations=observed, record={**record, **change})
