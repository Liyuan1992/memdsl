"""Independently enumerate the remaining instructions before projecting obligations."""
from itertools import combinations, product

import pytest

from memdsl.applicability import check_applicability, select_applicability
from memdsl.view import resolve_view
from test_applicability import card, catalog, rule, workspace
from test_bound_retractions import WORDS, phrase


@pytest.fixture
def index():
    activities = tuple(WORDS)
    groups = [members for size in range(1, 4) for members in combinations(activities, size)]
    names = {members: "_".join(members) for members in groups}
    facts = [f'fact {name} {{ claim: "Fictional sample." scope: sample '
             'evidence { source: synthetic quote: "Sample." } }' for name in names.values()]
    cards = []
    for key, (obj, verb, item) in WORDS.items():
        refs = [names[g] for g in groups if key in g]
        cards.append(card(key, key, obj, ["boundary:" + name for name in refs],
                          action_aliases=[verb], object_aliases=[item],
                          memory_ids=["fact:" + name for name in refs]))
    view = resolve_view(workspace(*(rule(name) for name in names.values()), *facts,
                                  rule("always", scope="global"),
                                  rule("literal", extra='aliases: ["fold", "print", "折", "印"]')))
    return view, catalog(*cards), names


@pytest.mark.parametrize("lang", ["en", "zh"])
@pytest.mark.parametrize("size", [2, 3, 4])
def test_every_remaining_world_agrees_on_required_rules_and_context(index, size, lang):
    view, entries, names = index
    join, withdraw = (" and ", ". Cancel one of them") if lang == "en" else ("以及", "。撤销其中一项")
    for keys in product(WORDS, repeat=size):
        request = join.join(phrase(k, lang) for k in keys)
        for losses in range(1, size + 1):
            # Occurrences are distinct even when activities or their obligations repeat.
            worlds = [{keys[i] for i in remaining}
                      for remaining in combinations(range(size), size - losses)]
            common = set.intersection(*worlds)
            possible = set.union(*worlds) - common
            refs = {name for members, name in names.items() if all(w.intersection(members) for w in worlds)}
            rules = {"boundary:always"} | {"boundary:" + ref for ref in refs}
            if all(w.intersection({"fold", "print"}) for w in worlds):
                rules.add("boundary:literal")
            plan = select_applicability(view, request + withdraw * losses, catalog=entries)
            assert set(plan["intent_ids"]) == common
            assert set(plan["trace"]["possible_intent_ids"]) == possible
            assert set(plan["selected_ids"]) == rules
            assert set(plan["memory_ids"]) == {"fact:" + ref for ref in refs}


@pytest.mark.parametrize(("text", "certain", "possible"), [
    ("Mark tile. Fold leaf and print card. Cancel one of them.", {"mark"}, {"fold","print"}),
    ('Fold leaf and print card. The notice reads "cancel one of them".', {"fold","print"}, set()),
    ("Fold leaf and print card. If the lamp glows, cancel one of them. Cancel one of them.",
     set(), {"fold","print"}),
    ("Fold leaf and print card. Cancel one of them. Print card instead.", {"print"}, {"fold"}),
    ("Fold leaf. Print card. Cancel one of the two tasks. Mark tile.", {"mark"}, {"fold","print"}),
    ("Fold leaf or print card. Cancel one of the two tasks. Mark tile.", {"mark"}, {"fold","print"}),
    ("Fold leaf and print card. Cancel one of the three tasks.", set(), {"fold","print"}),
])
def test_scope_quote_condition_and_replacement(index, text, certain, possible):
    view, entries, _ = index
    result = check_applicability(view, text, "blot", catalog=entries)
    assert set(result["intent_ids"]) == certain
    assert set(result["trace"]["possible_intent_ids"]) == possible
    assert result["verdict"] == "block" and "boundary:always" in result["selected_ids"]


@pytest.mark.parametrize("lang", ["en", "zh"])
@pytest.mark.parametrize("repeated", [False, True])
@pytest.mark.parametrize("replace", [False, True])
def test_named_withdrawal_from_a_pool_only_removes_surviving_occurrences(index, lang, repeated, replace):
    view, entries, names = index
    for first, second, target in product(WORDS, repeat=3):
        if target not in (first, second):
            continue
        tasks = [phrase(k, lang) for k in (first, second)]
        named = phrase(target, lang, bound=True)
        extra = next(k for k in WORDS if k not in {first, second})
        if lang == "en":
            task = " and ".join(tasks) + ". Cancel one of them. "
            edit = "Cancel " + named
            task += (edit + ". " if repeated else "") + edit
            if replace:
                task += " and " + phrase(extra, lang) + " instead"
        else:
            task = "以及".join(tasks) + "。撤销其中一项。"
            edit = "撤销" + named
            task += (edit + "。" if repeated else "") + edit
            if replace:
                task += "，改为" + phrase(extra, lang)
        worlds = [{k} - {target} for k in (first, second)]
        if replace:
            for world in worlds:
                world.add(extra)
        known = set.intersection(*worlds)
        required = {name for members, name in names.items() if all(w.intersection(members) for w in worlds)}
        rules = {"boundary:always"} | {"boundary:" + r for r in required}
        if all(w.intersection({"fold", "print"}) for w in worlds):
            rules.add("boundary:literal")
        result = select_applicability(view, task, catalog=entries)
        assert set(result["intent_ids"]) == known
        assert set(result["trace"]["possible_intent_ids"]) == set.union(*worlds) - known
        assert set(result["memory_ids"]) == {"fact:" + name for name in required}
        assert set(result["selected_ids"]) == rules


def test_hidden_shared_memory_is_never_disclosed_by_a_partitive():
    hidden = "internal_sample"
    cards = catalog(card("a", "fold", "leaf", memory_ids=["fact:" + hidden]),
                    card("b", "print", "card", memory_ids=["fact:" + hidden]))
    view = workspace('fact ' + hidden + ' { claim: "Fictional shade." scope: sample '
                     'access_policy { readers: [keeper] } evidence { source: synthetic quote: "Sample." } }')
    result = select_applicability(view, "Fold leaf and print card. Cancel one of them.", catalog=cards)
    assert result["memory_ids"] == [] and hidden not in str(result)
