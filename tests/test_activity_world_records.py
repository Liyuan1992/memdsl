"""Cross-entry-point properties for a trusted host's feasible task interpretations."""
from copy import deepcopy
from dataclasses import replace
import itertools
import json

import pytest

from memdsl import compile_workspace, resolve_view
from memdsl.applicability import TaskIntent, check_applicability, check_record, record_ordered_activities, record_worlds, replay_intent
from memdsl.cli import main


@pytest.fixture
def scenario(tmp_path):
    source = tmp_path / "sample.mem"
    source.write_text("""
        boundary seal { rule: "Omit indigo." force: hard status: active scope: tiles
          guard { deny_any: ["indigo"] } evidence { source: fictional quote: "Tile seal." } }
        boundary universal { rule: "Omit ochre." force: hard status: active scope: global
          guard { deny_any: ["ochre"] } evidence { source: fictional quote: "Pigment." } }
        fact primer { claim: "The primer is amber." status: active scope: guide
          evidence { source: fictional quote: "Primer." } }
        fact card { claim: "A card goes with folded tiles." status: active scope: booklet
          evidence { source: fictional quote: "Folding card." } }
        fact staff { claim: "A calibration note." status: active scope: internal
          access_policy { readers: [curator] } evidence { source: fictional quote: "Staff." } }
    """, encoding="utf-8")
    catalog = {"schema_version": "memdsl.intent_catalog.example.v1", "intents": [
        {"id": key, "action": key, "object": "tile", "domain": "tiles",
         "rule_ids": rules, "memory_ids": memories}
        for key, rules, memories in (
            ("fold", ["boundary:seal"], ["fact:primer", "fact:card"]),
            ("mark", ["boundary:seal"], ["fact:primer"]),
            ("wash", [], []),
        )]}
    return source, resolve_view(compile_workspace(str(source))), catalog, "Prepare the requested tile."


@pytest.mark.parametrize("version", ["host.feasible_activities.v1", "memdsl.feasible_activities.v2"])
def test_activity_membership_is_independent_of_delivery_count(scenario, version):
    _, view, catalog, task = scenario
    # These fictional receipts represent distinct completed objects.
    # A host can count them, while the record identifies applicable activities.
    def projected(receipts):
        world = [activity for _, activity in receipts]
        return record_worlds(view, task, catalog=catalog, worlds=[world],
                             schema_version=version, provenance="fixture")

    one = [("tile-a", "fold")]
    for size in range(2, 6):
        many = [(str(i), "fold") for i in range(size)]
        assert len(set(many)) != len(set(one))
        assert projected(one) == projected(many)


def test_world_projection_matches_the_definition(scenario):
    _, view, catalog, task = scenario
    activities = {card["id"]: card for card in catalog["intents"]}
    options = [set(s) for n in range(4) for s in itertools.combinations(activities, n)]
    for n in range(1, len(options) + 1):
        for family in itertools.combinations(options, n):
            shared = {}
            for field in ("rule_ids", "memory_ids"):
                sets = [{ref for key in outcome for ref in activities[key][field]} for outcome in family]
                shared[field] = set.intersection(*sets)
            record = record_worlds(view, task, catalog=catalog, worlds=[sorted(s) for s in family],
                                   provenance="synthetic-form")
            result = check_record(view, task, "indigo", catalog=catalog, record=record)
            assert set(result["selected_ids"]) == shared["rule_ids"] | {"boundary:universal"}
            assert set(result["memory_ids"]) == shared["memory_ids"]
            assert set(result["intent_ids"]) == set.intersection(*family)
            assert result["verdict"] == ("block" if shared["rule_ids"] else
                                         "allow" if n == 1 and family[0] else "needs_review")


@pytest.mark.parametrize("task,worlds", [
    ("fold tile or mark tile", (("fold",), ("mark",))),
    ("if dry, fold tile; otherwise mark tile", (("fold",), ("mark",))),
    ("折纸片或者标纸片", (("fold",), ("mark",))),
    ("fold tile or operate telescope", (("fold",), ())),
    ("maybe fold tile", (("fold",), ())),
    ("fold tile and mark tile", (("fold", "mark"),)),
])
@pytest.mark.parametrize("membership", tuple(itertools.product((False, True), repeat=2)))
def test_local_context_is_present_in_every_requested_alternative(scenario, task, worlds, membership):
    _, view, catalog, _ = scenario
    owners = {key for key, has_memory in zip(("fold", "mark"), membership) if has_memory}
    for card in catalog["intents"]:
        card["memory_ids"] = ["fact:primer"] if card["id"] in owners else []
        card["object_aliases"] = ["纸片"]
        if card["id"] in ("fold", "mark"):
            card["action_aliases"] = ["折" if card["id"] == "fold" else "标"]

    expected = ["fact:primer"] if all(owners.intersection(world) for world in worlds) else []
    result = check_applicability(view, task, "plain", catalog=catalog)
    assert result["memory_ids"] == expected
    assert set(result["trace"]["memory_reasons"]) == set(expected)


def test_local_shared_context_respects_visibility_and_reference_roles(scenario):
    _, view, catalog, _ = scenario
    first, second = catalog["intents"][:2]
    first["memory_ids"] = ["fact:staff"]
    second["memory_ids"] = ["fact:staff", "boundary:seal", "fact:primer"]
    first["rule_ids"].append("fact:primer")
    second["rule_ids"] = []
    task = "fold tile or mark tile"
    result = check_applicability(view, task, "plain", catalog=catalog)
    assert result["memory_ids"] == []
    assert "boundary:seal" not in result["selected_ids"]
    assert "fact:staff" not in json.dumps(result)
    trusted = resolve_view(view.compiled, replace(view.context, principal="curator", principal_trusted=True))
    assert check_applicability(trusted, task, "plain", catalog=catalog)["memory_ids"] == ["fact:staff"]


@pytest.mark.parametrize("version,memories", [
    ("host.feasible_activities.v1", []),
    ("memdsl.feasible_activities.v2", ["fact:primer"]),
])
def test_cli_replays_worlds_and_preserves_prior_wire_contract(scenario, tmp_path, capsys, version, memories):
    source, view, catalog, task = scenario
    record = record_worlds(view, task, catalog=catalog, worlds=[["mark"], ["fold"]], provenance="form",
                           schema_version=version)
    (tmp_path / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    (tmp_path / "record.json").write_text(json.dumps(record), encoding="utf-8")
    args = ["check", str(source), "-t", task, "--json", "--intent-catalog", str(tmp_path / "catalog.json"),
            "--intent-decision", str(tmp_path / "record.json")]
    for candidate, code in (("indigo", 1), ("ochre", 1), ("plain", 2)):
        sdk = check_record(view, task, candidate, catalog=catalog, record=record)
        assert sdk["memory_ids"] == memories
        assert main([*args, "-c", candidate]) == code
        assert json.loads(capsys.readouterr().out) == sdk


def test_world_binding_includes_original_observations_even_when_derived_rules_overlap(scenario):
    _, view, catalog, task = scenario
    observation = TaskIntent(confirmed_rule_ids=["boundary:seal"])
    record = record_worlds(view, task, catalog=catalog, worlds=[["fold"], ["mark"]], provenance="review",
                           observations=observation)
    for changed in (TaskIntent(), replace(observation, scopes=["other"])):
        with pytest.raises(ValueError, match="bound"):
            replay_intent(view, task, catalog=catalog, observations=changed, record=record)
    for field, value in (("worlds", [[]]), ("out_of_scope", 0), ("provenance", "other"), ("exceptions", ["x"])):
        with pytest.raises(ValueError):
            check_record(view, task, "indigo", catalog=catalog, observations=observation,
                         record={**record, field: value})


def test_shared_memory_is_resolved_under_view_grants(scenario):
    _, view, supplied, task = scenario
    catalog = deepcopy(supplied)
    for item in catalog["intents"]:
        item["memory_ids"].append("fact:staff")
    def decide(active):
        record = record_worlds(active, task, catalog=catalog, worlds=[["fold"], ["mark"]], provenance="form")
        return check_record(active, task, "plain", catalog=catalog, record=record)
    hidden = decide(view)
    assert hidden["verdict"] == "needs_review" and "fact:staff" not in json.dumps(hidden)
    trusted = resolve_view(view.compiled, replace(view.context, principal="curator", principal_trusted=True))
    assert set(decide(trusted)["memory_ids"]) == {"fact:primer", "fact:staff"}


def test_scope_is_attached_to_the_world_in_which_external_work_occurs(scenario):
    _, view, catalog, task = scenario
    worlds = [{"activities": ["mark"], "outside": False}, {"activities": ["mark"], "outside": True}]
    record = record_worlds(view, task, catalog=catalog, worlds=worlds, provenance="form")
    assert record["worlds"] == worlds
    assert check_record(view, task, "plain", catalog=catalog, record=record)["verdict"] == "needs_review"
    assert check_record(view, task, "indigo", catalog=catalog, record=record)["verdict"] == "block"
    for outcomes, expected in (([worlds[1]], "resolved"), ([{"activities": [], "outside": True}], "out_of_scope"),
                               ([[]], "unclear")):
        record = record_worlds(view, task, catalog=catalog, worlds=outcomes, provenance="form")
        assert check_record(view, task, "plain", catalog=catalog, record=record)["intent_status"] == expected
        assert check_record(view, task, "ochre", catalog=catalog, record=record)["verdict"] == "block"
    with pytest.raises(ValueError):
        record_worlds(view, task, catalog=catalog, worlds=worlds, out_of_scope=True, provenance="form")


def test_ordered_occurrences_preserve_guards_outside_the_withdrawal_scope(scenario):
    _, view, catalog, task = scenario
    for order in itertools.permutations([("paper", "fold"), ("ink", "mark"), ("ink", "wash")]):
        events = [{"scope": scope, "request": key} for scope, key in order]
        for target in ("paper", "ink", None):
            removed = next(i for i, (scope, _) in enumerate(order) if target is None or scope == target)
            survivors = {key for i, (_, key) in enumerate(order) if i != removed}
            for owner in ("fold", "mark", "wash"):
                for card in catalog["intents"]:
                    card["rule_ids"] = ["boundary:seal"] if card["id"] == owner else []
                    card["memory_ids"] = ["fact:primer"] if card["id"] == owner else []
                record = record_ordered_activities(view, task, catalog=catalog, complete=True, provenance="form",
                                                   histories=[events + [{"withdraw_first": target}]])
                result = check_record(view, task, "indigo", catalog=catalog, record=record)
                assert set(result["intent_ids"]) == survivors
                assert (result["verdict"] == "block") == (owner in survivors)
                assert result["memory_ids"] == (["fact:primer"] if owner in survivors else [])


def test_ordered_occurrences_bind_input_even_when_a_duplicate_or_outside_operation_is_withdrawn(scenario):
    _, view, catalog, task = scenario
    fold = {"request": "fold", "scope": "paper"}
    external = {"outside": True, "scope": "ink"}
    remove = {"withdraw_first": "paper"}
    histories = [[fold, external, fold.copy(), remove], [external, fold, remove]]
    record = record_ordered_activities(view, task, catalog=catalog, histories=histories,
                                       complete=True, provenance="editor")
    intent = replay_intent(view, task, catalog=catalog, observations=TaskIntent(), record=record)
    assert not intent.confirmed_intent_ids and intent.possible_intent_ids == ("fold",)
    assert intent.uncertain and not intent.out_of_scope
    original = deepcopy(record)
    fold["scope"] = "edited"
    assert record == original
    for mutate in (lambda r: r["histories"][0].reverse(),
                   lambda r: r["histories"][0].pop(1),
                   lambda r: r["histories"][0][0].update(scope="ink"),
                   lambda r: r.update(provenance="another source")):
        modified = deepcopy(original)
        mutate(modified)
        with pytest.raises(ValueError):
            check_record(view, task, "plain", catalog=catalog, record=modified)


@pytest.mark.parametrize("history", [
    [{"withdraw_first": "ink"}],
    [{"request": "fold", "scope": "ink"}, {"withdraw_first": "Ink"}],
    [{"request": "unlisted", "scope": "ink"}, {"withdraw_first": None}],
    [{"outside": False, "scope": "ink"}], [{"outside": 1, "scope": "ink"}],
    [{"request": "fold", "scope": ""}], [{"request": "fold", "scope": " ink"}],
    [{"request": "fold", "scope": "ink", "outside": True}],
])
def test_ordered_occurrences_require_bound_references_and_explicit_scope(scenario, history):
    _, view, catalog, task = scenario
    with pytest.raises(ValueError):
        record_ordered_activities(view, task, catalog=catalog, complete=True, provenance="form", histories=[history])
    with pytest.raises(ValueError):
        record_ordered_activities(view, task, catalog=catalog, complete=False, provenance="form", histories=[[]])


def test_ordered_occurrences_replay_through_cli_and_keep_mandatory_global_rule(scenario, tmp_path, capsys):
    source, view, catalog, task = scenario
    history = [{"scope": "paper", "request": "fold"}, {"withdraw_first": None}]
    record = record_ordered_activities(view, task, catalog=catalog, histories=[history, []], complete=True,
                                       provenance="confirmed cancellation")
    (tmp_path / "catalog.json").write_text(json.dumps(catalog), "utf-8")
    (tmp_path / "history.json").write_text(json.dumps(record), "utf-8")
    for draft, code in (("indigo", 0), ("ochre", 1)):
        observed = check_record(view, task, draft, catalog=catalog, record=record)
        assert observed["selected_ids"] == ["boundary:universal"] and not observed["intent_ids"]
        status = main(["check", str(source), "-t", task, "-c", draft, "--json", "--intent-catalog",
                       str(tmp_path / "catalog.json"), "--intent-decision", str(tmp_path / "history.json")])
        assert status == code and json.loads(capsys.readouterr().out) == observed
