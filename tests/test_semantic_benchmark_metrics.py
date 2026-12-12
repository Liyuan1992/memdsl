"""Independent, fictional denominators and data boundaries for the scoring tool."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def runner():
    script = Path(__file__).resolve().parents[1] / "benchmarks" / "semantic_applicability.py"
    spec = importlib.util.spec_from_file_location("semantic_benchmark", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_confirmed_execution_matches_independent_playhouse_holdout(runner):
    example = Path(__file__).resolve().parents[1] / "examples" / "semantic-check"
    report = runner.benchmark(
        example / "memory.mem", example / "catalog.json", example / "holdout.jsonl",
        host_paths=[], repeats=1,
    )
    failures = [row["id"] for row in report["contract_cases"] if not row["ok"]]
    assert report["case_count"] == 36
    assert not failures, failures


def record(name, expected_ids, selected, verdict, predicted_verdict, *,
           exception=False, unclear=False):
    statuses = {key: "passed" for key in expected_ids}
    if verdict == "block":
        statuses[expected_ids[-1]] = "violated"
    statuses.update({"C": "exception_applied"} if exception else {})
    evaluated = {key: "passed" for key in selected}
    if predicted_verdict == "block":
        evaluated[expected_ids[-1]] = "violated"
    intent = {"intent_status": "unclear" if unclear else "resolved",
              "intent_ids": [] if unclear else ["illustrate"]}
    return {
        "id": name, "local_ms": [1], "host_decision_used": False,
        "expected": {**intent, "applicable_rule_ids": expected_ids, "verdict": verdict,
                     "exceptions_applied": {"C": ["editor"]} if exception else {},
                     "rule_statuses": statuses},
        "prediction": {**intent, "selected_ids": selected, "verdict": predicted_verdict,
                       "exceptions_applied": {}, "rule_statuses": evaluated},
    }


def test_micro_denominators_unclear_and_exception_execution(runner):
    rows = [
        record("extra", ["G", "A"], ["G", "A", "B"], "block", "block"),
        record("miss", ["G", "B"], ["G"], "block", "allow"),
        record("abstain", ["G"], ["G"], "needs_review", "needs_review", unclear=True),
        record("waiver", ["G", "C"], ["G", "C"], "allow", "allow", exception=True),
    ]
    for excluded, tp, denominator in (([], 6, 16), (["G"], 2, 12)):
        actual = runner.metrics(rows, ["G", "A", "B", "C"], exclude_globals=excluded)
        assert (actual["tp"], actual["fp"], actual["fn"], actual["tn"]) == (tp, 1, 1, 8)
        assert sum(actual[name] for name in ("tp", "fp", "fn", "tn")) == denominator
        assert actual["constraint_recall"] == tp / (tp + 1)
        assert actual["false_trigger_rate"] == 1 / 9
        assert actual["precision"] == tp / (tp + 1)
        assert (actual["verdict_correct"], actual["exceptions_correct"],
                actual["rule_set_correct"], actual["joint_correct"]) == (3, 3, 2, 1)
        assert (actual["intent_correct"], actual["intent_denominator"]) == (4, 4)
        assert (actual["false_allows"], actual["false_blocks"], actual["wrong_needs_review"]) == (1, 0, 0)
        assert (actual["per_rule_guard_correct"], actual["per_rule_guard_denominator"]) == (
            (1, 3) if excluded else (5, 7))
    del rows[2]["prediction"]["intent_ids"]
    result = runner.metrics(rows, ["G", "A", "B", "C"])
    assert (result["intent_correct"], result["intent_denominator"]) == (3, 4)
    lexical = runner.metrics(rows, ["G", "A", "B", "C"], intent_output=False)
    assert (lexical["intent_denominator"], lexical["end_to_end_task_correct"]) == (0, None)


def test_zero_opportunity_rates_and_invalid_ids(runner):
    row = record("neutral", ["G"], ["G"], "allow", "allow")
    metrics = runner.metrics([row], ["G"], exclude_globals=["G"])
    for key in ("constraint_recall", "precision", "false_trigger_rate"):
        assert metrics[key] is None
    assert metrics["rule_set_accuracy"] == 1
    row["prediction"]["selected_ids"].append("missing")
    with pytest.raises(ValueError, match="unknown evaluated rule"):
        runner.metrics([row], ["G"])


def test_case_gold_and_scenario_metadata_cannot_enter_predictions(tmp_path, monkeypatch, runner):
    # Identical observations carry deliberately different gold sets. Only the
    # isolated oracle receives the differing IDs. A prediction sees neither.
    workspace = tmp_path / "studio.mem"
    rules = []
    for name, scope in (("global", "global"), ("ink", "printing")):
        rules.append(f'''boundary {name} {{ rule: "Sample." force: hard scope: {scope}
                     guard {{ deny_any: ["striped"] }}
                     evidence {{ source: synthetic quote: "Sample." }} }}''')
    workspace.write_text("\n".join(rules), encoding="utf-8")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schema_version": "memdsl.intent_catalog.example.v1",
                                   "intents": []}), encoding="utf-8")
    identifier = "boundary:global"
    cases = []
    for name, ids in (("x", [identifier]), ("y", [identifier, "boundary:ink"])):
        cases.append({
            "id": name, "scenario_family": "fictional-" + name, "language": "en",
            "task": "make a diagram", "candidate": "white", "context": {"domain": "studio"},
            "exceptions": [], "expected": {
                "intent_status": "resolved", "intent_ids": ["illustrate"],
                "applicable_rule_ids": ids, "rule_statuses": {k: "passed" for k in ids},
                "exceptions_applied": {}, "execution_verdict": "allow", "verdict": "allow",
            },
        })
    data = tmp_path / "cases.jsonl"
    data.write_text("\n".join(map(json.dumps, cases)), encoding="utf-8")
    observed = []

    def capture(view, catalog, inputs, route, host_decision=None):
        observed.append((route, dict(inputs), host_decision))
        return {
            "intent_status": "resolved", "intent_ids": ["illustrate"], "selected_ids": [identifier],
            "rule_statuses": {identifier: "passed"}, "exceptions_applied": {}, "verdict": "allow",
        }

    monkeypatch.setattr(runner, "predict", capture)
    result = runner.benchmark(workspace, catalog, data, [], 1)
    assert result["contract_correct"] == 2
    assert [c["result"]["selected_ids"] for c in result["contract_cases"]] == [
        [identifier], [identifier, "boundary:ink"]]
    assert len(observed) == 6
    for route in ("lexical", "aliases", "structured_and_aliases"):
        inputs = [item[1] for item in observed if item[0] == route]
        assert inputs == [{"task": "make a diagram", "candidate": "white",
                           "context": {"domain": "studio"}, "exceptions": []}] * 2
        assert result["routes"][route]["overall"]["rule_set_correct"] == 1
    assert all(item[2] is None for item in observed)

    # Putting a trusted assertion inside ordinary observation fields is invalid.
    cases[0]["context"]["confirmed_rule_ids"] = ["boundary:ink"]
    data.write_text("\n".join(map(json.dumps, cases)), encoding="utf-8")
    with pytest.raises(ValueError, match="dataset context"):
        runner.benchmark(workspace, catalog, data, [], 1)
    del cases[0]["context"]["confirmed_rule_ids"]
    data.write_text("\n".join(map(json.dumps, cases)), encoding="utf-8")
    host = tmp_path / "attested.json"
    host.write_text(json.dumps({"x": {"confirmed_rule_ids": ["boundary:ink"],
                                      "provenance": "fixture"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="host intent decisions"):
        runner.benchmark(workspace, catalog, data, [host], 1)
    host.write_text(json.dumps({"x": {"confirmed_intent_ids": ["illustrate"],
                                      "provenance": "fixture"}}), encoding="utf-8")
    result = runner.benchmark(workspace, catalog, data, [host], 1)
    assert result["routes"]["attested"]["host_decisions"] == 1
    calls = [item[2] for item in observed if item[0] == "attested"]
    assert calls == [{"confirmed_intent_ids": ["illustrate"], "provenance": "fixture"}, None]


def test_alias_route_drops_observed_slots_and_host_fallback_keeps_them(monkeypatch, runner):
    intents = []

    def capture(view, task, candidate, *, intent, catalog, exceptions):
        intents.append(intent)
        assert (task, candidate, exceptions) == ("make sketch", "white", ["waive"])
        return {"intent_ids": [], "intent_status": "unclear", "selected_ids": [],
                "verdict": "needs_review", "unresolved": [],
                "execution": {"evaluated": [], "exceptions_applied": []}}

    monkeypatch.setattr(runner, "check_applicability", capture)
    inputs = {"task": "make sketch", "candidate": "white", "exceptions": ["waive"],
              "context": {"domain": "studio", "action": "draw"}}
    for route in ("aliases", "structured_and_aliases", "external"):
        runner.predict(None, None, inputs, route, None)
    runner.predict(None, None, inputs, "external", {"confirmed_intent_ids": ["draw"]})
    assert (intents[0].domain, intents[0].action, intents[0].confirmed_intent_ids) == ("", "", ())
    assert intents[1] == intents[2]
    assert (intents[2].domain, intents[2].action, intents[2].confirmed_intent_ids) == ("studio", "draw", ())
    assert (intents[3].domain, intents[3].action, intents[3].confirmed_intent_ids) == ("studio", "draw", ("draw",))


def test_replayed_exceptions_are_observed_even_when_verdict_requires_review(runner):
    from memdsl.model import Workspace
    from memdsl.parser import parse_text

    ws = Workspace()
    ws.add_document(parse_text('''boundary pigment {
        rule: "Use plain pigment." force: hard scope: global exceptions: [editor]
        guard { deny_any: ["striped"] }
        evidence { source: synthetic quote: "Plain pigment." }
    }''', file="studio.mem"))
    view = runner.resolve_view(ws)
    catalog = {"schema_version": "memdsl.intent_catalog.example.v1", "intents": []}
    inputs = {"task": "consider the sketch", "candidate": "striped", "context": {},
              "exceptions": ["editor"]}
    for route, host, verdict in (("lexical", None, "allow"),
                                 ("aliases", None, "needs_review"),
                                 ("structured_and_aliases", None, "needs_review"),
                                 ("external", {"out_of_scope": True}, "allow")):
        actual = runner.predict(view, catalog, inputs, route, host)
        assert actual["verdict"] == verdict
        assert actual["rule_statuses"] == {"boundary:pigment": "exception_applied"}
        assert actual["exceptions_applied"] == {"boundary:pigment": ["editor"]}
