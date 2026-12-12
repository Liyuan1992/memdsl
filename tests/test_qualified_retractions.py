"""Compare a catalog-qualified edit with feasible worlds formed independently by removing the named position."""
from itertools import permutations

import pytest

from memdsl.view import resolve_view
from memdsl.applicability import check_applicability, check_record, record_worlds, select_applicability
from test_applicability import card, catalog, rule, workspace
from test_bound_retractions import WORDS, inventory, phrase


@pytest.mark.parametrize("lang", ["en", "zh"])
@pytest.mark.parametrize("marker", [0, 1, 2])
def test_unique_object_replay(inventory, lang, marker):
    view, entries = inventory
    view = resolve_view(view)
    for keys in permutations(WORDS):
        for target in keys:
            object_name, _, zh = WORDS[target]
            if lang == "en":
                desc = ["the " + object_name, "the " + object_name, phrase(target, lang)][marker]
                edit = ["Cancel exactly one: ", "Withdraw one task, namely ", "Revoke one item — "][marker] + desc
                task = " and ".join(phrase(k, lang) for k in keys) + ". " + edit
            else:
                desc = [zh, zh + "那项", phrase(target, lang)][marker]
                edit = ["撤销一项：", "只取消一件，具体撤掉的是", "撤回一项，即"][marker] + desc
                task = "以及".join(phrase(k, lang) for k in keys) + "。" + edit
            remaining = set(keys) - {target}
            rec = record_worlds(view, task, catalog=entries, worlds=[sorted(remaining)], provenance="synthetic")
            for draft in (target, keys[0] + " shared"):
                plan = check_applicability(view, task, draft, catalog=entries)
                replay = check_record(view, task, draft, catalog=entries, record=rec)
                assert plan["intent_status"] == "resolved"
                for field in ("selected_ids", "memory_ids", "possible_ids", "intent_ids", "execution", "verdict"):
                    assert plan[field] == replay[field]


def test_unbound_name_requires_review(inventory):
    view, entries = inventory
    for target in ("the tray", "the clay", "fold the gate"):
        plan = select_applicability(view, "Fold leaf and print card. Cancel one: " + target, catalog=entries)
        assert plan["intent_status"] == "unclear"
        assert "boundary:always" in plan["selected_ids"]


def test_overlapping_object_names_require_a_disambiguating_verb():
    entries = catalog(card("fold", "fold", "card", ["boundary:fold", "boundary:shared"]),
                      card("print", "print", "card", ["boundary:print", "boundary:shared"]))
    v = workspace(*(rule(k) for k in ("fold", "print", "shared")))
    task = "Fold the card and print the card. Withdraw one task, namely "
    ambiguous = select_applicability(v, task + "the card", catalog=entries)
    assert ambiguous["intent_status"] == "unclear"
    assert set(ambiguous["selected_ids"]) == {"boundary:fold", "boundary:print", "boundary:shared"}
    specific = select_applicability(v, task + "fold the card", catalog=entries)
    assert specific["intent_status"] == "resolved"
    assert set(specific["selected_ids"]) == {"boundary:print", "boundary:shared"}


def test_non_instruction_quote_preserves_both_original_requests(inventory):
    v, cat = inventory
    plan = select_applicability(v, 'Fold leaf and print card. The poster says "cancel exactly one: the leaf".', catalog=cat)
    assert set(plan["intent_ids"]) == {"fold", "print"}

@pytest.mark.parametrize(("task", "qualifier"), [
    ("Fold leaf, fold leaf and print card", "the leaf"),
    ("Fold leaf and print card", "the tile"),
    ("Fold leaf or print card", "the leaf"),
])
def test_missing_or_nonunique_binding_preserves_prior_rules_and_requests(inventory, task, qualifier):
    view, entries = inventory
    before = select_applicability(view, task, catalog=entries)
    after = select_applicability(view, task + ". Cancel one task: " + qualifier, catalog=entries)
    assert after["unresolved"] and after["intent_status"] == "unclear"
    for field in ("selected_ids", "memory_ids", "intent_ids", "possible_ids"):
        assert after[field] == before[field]


def test_object_name_with_task_noun_is_matched_in_full():
    entries = catalog(card("fold", "fold", "clay", ["boundary:fold", "boundary:shared"]),
                      card("print", "print", "clay job", ["boundary:print", "boundary:shared"]))
    v = workspace(*(rule(k) for k in ("fold", "print", "shared")))
    plan = select_applicability(v, "Fold clay and print clay job. Cancel one: the clay job.", catalog=entries)
    assert plan["intent_status"] == "resolved"
    assert set(plan["selected_ids"]) == {"boundary:fold", "boundary:shared"}
