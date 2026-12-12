"""Only a complete, unconditionally bound reference may replace prior activity."""
from itertools import permutations

import pytest

from memdsl.applicability import check_applicability, select_applicability
from test_applicability import card, catalog, rule, workspace


WORDS = {"fold": ("leaf", "折", "叶"), "print": ("card", "印", "卡"), "mark": ("tile", "刻", "砖")}


@pytest.fixture
def inventory():
    index = catalog(*(card(k, k, obj, ["boundary:" + k, "boundary:shared"],
                           action_aliases=[zh], object_aliases=[item])
                      for k, (obj, zh, item) in WORDS.items()))
    view = workspace(*(rule(k, guard=f'deny_any: ["{k}"]') for k in (*WORDS, "shared")),
                     rule("always", scope="global", guard='deny_any: ["always"]'))
    return view, index


def phrase(key, language, bound=False):
    obj, verb, item = WORDS[key]
    if language == "zh":
        return verb + item + ("这项安排" if bound else "")
    return ("that " + key + " of the " if bound else key + " the ") + obj


@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("replacement", [True, False])
def test_only_named_prior_activity_is_retired(inventory, language, replacement):
    view, index = inventory
    for withdrawn, retained, new in permutations(WORDS):
        a, b, c = (phrase(k, language) for k in (withdrawn, retained, new))
        target = phrase(withdrawn, language, True)
        task = (f"{a} and {b}. Cancel {target}" if language == "en" else f"{a}以及{b}。撤销{target}")
        if replacement:
            task += (f" and {c} instead" if language == "en" else f"，改为{c}")
        remaining = {retained, new} if replacement else {retained}
        result = select_applicability(view, task, catalog=index)
        assert result["intent_status"] == "resolved"
        assert set(result["intent_ids"]) == remaining
        required = remaining | {"shared", "always"}
        assert set(result["selected_ids"]) == {"boundary:" + k for k in required}
        for draft in (*WORDS, "always", "shared", "plain"):
            verdict = check_applicability(view, task, draft, catalog=index)["verdict"]
            assert verdict == ("block" if draft in required else "allow")


@pytest.mark.parametrize("suffix", [
    ", only if the lamp turns blue", ", unless the machine is repaired", ", according to the brochure",
    ", print the card", ", correction: if it is wet, print the card", ", maybe print the card instead",
])
def test_uncertified_suffix_does_not_unconditionally_retire_a_prior_task(inventory, suffix):
    view, index = inventory
    task = "Fold the leaf. Cancel that fold of the leaf" + suffix
    plan = select_applicability(view, task, catalog=index)
    assert "fold" in set(plan["intent_ids"]) | set(plan["trace"]["possible_intent_ids"])
    assert "boundary:always" in plan["selected_ids"]


@pytest.mark.parametrize("suffix", ["，只有灯变蓝时才这样做", "，根据上周的记录", "，印卡", "，改为如果有空就印卡"])
def test_chinese_tail_cannot_be_treated_as_an_unconditional_replacement(inventory, suffix):
    view, index = inventory
    task = "折叶。撤销折叶这项安排" + suffix
    plan = select_applicability(view, task, catalog=index)
    assert "fold" in set(plan["intent_ids"]) | set(plan["trace"]["possible_intent_ids"])
    assert "boundary:always" in plan["selected_ids"]


def test_withdrawing_one_unspecified_of_two_does_not_disable_shared_guard(inventory):
    view, index = inventory
    task = "折叶以及印卡。撤销它，另一项照做。"
    result = check_applicability(view, task, "shared", catalog=index)
    assert "boundary:shared" in result["selected_ids"] and result["verdict"] == "block"


def test_quoted_retraction_and_ordinary_cancel_do_not_bind(inventory):
    view, index = inventory
    index = catalog(*index["intents"], card("void", "cancel", "booking"))
    task = 'Print the card. The transfer note says “cancel that print of the card”. Cancel booking.'
    assert set(select_applicability(view, task, catalog=index)["intent_ids"]) == {"print", "void"}
