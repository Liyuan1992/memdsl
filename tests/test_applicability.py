"""Independent synthetic fixtures for optional, candidate-blind applicability."""

import hashlib
import itertools
import json

import pytest

from memdsl.applicability import TaskIntent, check_applicability, select_applicability
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.view import resolve_view


def rule(name, *, scope="archive", extra="", guard='deny_any: ["blot"]', status="active"):
    return f'''boundary {name} {{
      rule: "Review synthetic print." force: hard status: {status} scope: {scope}
      exceptions: [curator] {extra} guard {{ {guard} }}
      evidence {{ source: synthetic quote: "Fictional specimen." }}
    }}'''


def workspace(*records, mode="report"):
    ws = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    ws.add_document(parse_text("\n".join(records), file="fictional/private-path.mem"))
    return ws


def card(key, action, artifact, rules=(), **extra):
    return {"id": key, "domain": "archive", "action": action, "object": artifact,
            "rule_ids": list(rules), **extra}


def catalog(*cards):
    return {"schema_version": "memdsl.intent_catalog.example.v1", "intents": list(cards)}


@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("conditional", [False, True])
@pytest.mark.parametrize("reinstate", [False, True])
def test_withdrawal_preserves_independent_work_and_reinstatement(language, conditional, reinstate):
    names = {"seal": ("seal card", "封卡"), "pack": ("pack box", "包盒")}
    entries = [card(k, *en.split(), ["boundary:" + k, "boundary:shared"],
                    action_aliases=[zh[0]], object_aliases=[zh[1]]) for k, (en, zh) in names.items()]
    view = resolve_view(workspace(*(rule(k, guard=f'deny_any: ["{k}"]') for k in (*names, "shared")),
                                  rule("always", scope="global", guard='deny_any: ["always"]')))
    for removed, kept in itertools.permutations(names):
        target, other = (names[k][language == "zh"] for k in (removed, kept))
        if language == "en":
            edit = "cancel the instruction to " + target
            edit = "if the bell rings, " + edit if conditional else edit
            text = f"{target} and {other}. {edit}." + (target if reinstate else "")
        else:
            edit = "撤销" + target + "的要求"
            edit = "若钟响，就" + edit if conditional else edit
            text = f"{target}以及{other}。{edit}。" + (target if reinstate else "")
        worlds = [{kept, removed}] if reinstate else [{kept}]
        if conditional:
            worlds.append({kept, removed})
        known = set.intersection(*worlds)
        possible = set.union(*worlds) - known
        required = {"shared", "always"} | known
        index = catalog(*entries)
        plan = select_applicability(view, text, catalog=index)
        assert set(plan["intent_ids"]) == known
        assert set(plan["trace"]["possible_intent_ids"]) == possible
        assert set(plan["selected_ids"]) == {"boundary:" + k for k in required}
        for marker in ("seal", "pack", "shared", "always", "plain"):
            verdict = check_applicability(view, text, marker, catalog=index)["verdict"]
            assert verdict == ("block" if marker in required else "needs_review" if possible else "allow")


@pytest.mark.parametrize("task", ["cancel booking", "seal card. cancel booking"])
def test_withdrawal_verb_can_be_a_catalog_activity(task):
    index = catalog(card("cancel", "cancel", "booking"), card("seal", "seal", "card"))
    expected = {"cancel", "seal"} if "seal" in task else {"cancel"}
    assert set(select_applicability(workspace(), task, catalog=index)["intent_ids"]) == expected


@pytest.mark.parametrize("conditional", [False, True])
@pytest.mark.parametrize("language", ["en", "zh"])
def test_withdrawal_of_a_group_keeps_later_work_and_global_rules(language, conditional):
    index = catalog(*(card(k, k, obj, ["boundary:" + k], action_aliases=[zh[0]], object_aliases=[zh[1]])
                      for k, obj, zh in (("cut", "tile", "切砖"), ("pack", "box", "包盒"), ("mark", "card", "标卡"))))
    view = resolve_view(workspace(*(rule(k) for k in ("cut", "pack", "mark")), rule("always", scope="global")))
    for order in itertools.permutations(("cut", "pack", "mark")):
        a, b, c = order
        words = {"cut": ("cut tile", "切砖"), "pack": ("pack box", "包盒"), "mark": ("mark card", "标卡")}
        first, second, later = (words[k][language == "zh"] for k in order)
        if language == "zh":
            repeal = "前面两项全部作废"
            edit = "如果钟响，就" + repeal if conditional else repeal
            task = f"{first}，{second}。{edit}。{later}。"
        else:
            repeal = "all previous instructions are withdrawn"
            edit = "if the bell rings, " + repeal if conditional else repeal
            task = f"{first} and {second}. {edit}. {later}."
        plan = select_applicability(view, task, catalog=index)
        assert set(plan["intent_ids"]) == {c}
        assert set(plan["trace"]["possible_intent_ids"]) == ({a, b} if conditional else set())
        assert set(plan["selected_ids"]) == {"boundary:always", "boundary:" + c}
        assert check_applicability(view, task, "blot", catalog=index)["verdict"] == "block"


@pytest.mark.parametrize("count,matches", [
    ("三", False), ("二", True), ("两", True), ("0002", True), ("000", False),
    pytest.param("9" * 5000, False, id="long-count"),
    pytest.param("0" * 4999 + "2", True, id="long-padded-count"),
])
def test_withdrawal_binds_only_counts_matching_the_known_prior_activities(count, matches):
    index = catalog(card("wrap", "裹", "盒", ["boundary:wrap"]), card("cut", "切", "砖", ["boundary:cut"]),
                    card("mark", "标", "卡"))
    view = resolve_view(workspace(rule("wrap"), rule("cut"), rule("always", scope="global")))
    task = f"裹盒，切砖。前面{count}项全部作废。标卡。"
    plan = select_applicability(view, task, catalog=index)
    assert plan["intent_ids"] == ["mark"]
    assert set(plan["trace"]["possible_intent_ids"]) == (set() if matches else {"wrap", "cut"})
    assert plan["selected_ids"] == ["boundary:always"]
    assert check_applicability(view, task, "clean", catalog=index)["verdict"] == ("allow" if matches else "needs_review")


@pytest.mark.parametrize("last, expected", [
    ("Correction: seal card instead.", {"seal"}),
    ("Cancel the previous instruction.", set()),
    ("The transfer note says “cancel the previous instruction”.", {"pack"}),
])
def test_withdrawal_whole_instruction_respects_order_and_quote_boundaries(last, expected):
    index = catalog(*(card(k, k, obj, ["boundary:" + k]) for k, obj in (
        ("mark", "slip"), ("pack", "box"), ("seal", "card"))))
    view = resolve_view(workspace(*(rule(k) for k in ("mark", "pack", "seal"))))
    plan = select_applicability(view, "Mark slip. Pack box. " + last, catalog=index)
    assert set(plan["intent_ids"]) == {"mark"} | expected
    assert set(plan["selected_ids"]) == {"boundary:" + k for k in {"mark"} | expected}


def test_withdrawal_cannot_reactivate_a_source_alias_from_retired_work():
    index = catalog(card("seal", "seal", "card"), card("pack", "pack", "box"))
    ws = workspace(rule("wet", extra='aliases: ["summer"]'))
    task = "Seal summer card and pack box. Cancel the instruction to seal card."
    plan = select_applicability(ws, task, catalog=index)
    assert plan["intent_ids"] == ["pack"]
    assert "boundary:wet" not in plan["selected_ids"]
    plan = select_applicability(ws, task + " Seal summer card.", catalog=index)
    assert "boundary:wet" in plan["selected_ids"]


@pytest.mark.parametrize("language", ["en", "zh"])
def test_unless_preserves_global_and_independent_obligations(language):
    index = catalog(card("pack", "pack", "box", ["boundary:pack"], action_aliases=["包"], object_aliases=["盒"]),
                    card("seal", "seal", "card", ["boundary:seal"], action_aliases=["封"], object_aliases=["卡"]))
    view = resolve_view(workspace(rule("pack"), rule("seal"), rule("always", scope="global")))
    for a, b in itertools.permutations(("pack", "seal")):
        words = {"pack": ("pack box", "包盒"), "seal": ("seal card", "封卡")}
        todo, uncertain = (words[k][language == "zh"] for k in (a, b))
        task = (f"{todo}. Unless the bell rings, {uncertain}." if language == "en"
                else f"{todo}。除非钟响，否则{uncertain}。")
        plan = select_applicability(view, task, catalog=index)
        assert plan["intent_ids"] == [a] and plan["trace"]["possible_intent_ids"] == [b]
        assert set(plan["selected_ids"]) == {"boundary:" + a, "boundary:always"}


STAMP = card("stamp_card", "stamp", "card", ["boundary:ink"],
             domain_aliases=["stacks"], action_aliases=["stamp it", "盖章"], object_aliases=["借阅卡"])
REPAIR = card("repair_box", "repair", "box")
CATALOG = catalog(STAMP, REPAIR)


@pytest.mark.parametrize(("first", "second", "task"), [
    ("east", "west", "east: seal card, and west: wrap parcel"),
    ("east", "west", "east: seal card and west: wrap parcel"),
    ("东室", "西室", "东室：封卡，且西室：包盒"),
    ("东室", "西室", "东室：封卡，以及西室：包盒"),
    ("东室", "西室", "东室：封卡和西室：包盒"),
])
def test_scoped_choice_explicit_header_after_conjunction(first, second, task):
    entries = [card("seal", "seal", "card", domain=first, action_aliases=["封"], object_aliases=["卡"])]
    for key, domain in (("near", first), ("far", second)):
        entries.append(card(key, "wrap", "parcel", ["boundary:" + key], domain=domain,
                            action_aliases=["包"], object_aliases=["盒"]))
    view = resolve_view(workspace(*(rule(k, guard=f'deny_any: ["{k}"]') for k in ("near", "far"))))
    for order in (entries, reversed(entries)):
        index = catalog(*order)
        plan = select_applicability(view, task, catalog=index)
        assert set(plan["intent_ids"]) == {"seal", "far"}
        assert check_applicability(view, task, "far", catalog=index)["verdict"] == "block"
        assert check_applicability(view, task, "near", catalog=index)["verdict"] == "allow"


@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("otherwise", [False, True])
def test_conditional_world_membership_before_observation(language, otherwise):
    actions = {"seal": ("seal card", "封卡片"), "wrap": ("wrap parcel", "包裹纸盒")}
    rules = {"seal": {"ink", "shared"}, "wrap": {"cord", "shared"}}
    index = catalog(*(card(k, *forms[0].split(), ["boundary:" + r for r in sorted(rules[k])],
                           action_aliases=[forms[1][:1]], object_aliases=[forms[1][1:]])
                      for k, forms in actions.items()))
    view = resolve_view(workspace(*(rule(k, guard=f'deny_any: ["{k}"]') for k in ("ink", "cord", "shared")),
                                  rule("always", scope="global", guard='deny_any: ["always"]')))
    for first, second in itertools.product(actions, repeat=2):
        a, b = (actions[k][language == "zh"] for k in (first, second))
        if language == "en":
            task = "if the bell rings then " + a + ("; otherwise " + b if otherwise else "")
        else:
            task = "如果铃响，就" + a + ("；否则" + b if otherwise else "")
        worlds = [{first}, {second} if otherwise else set()]
        certain = set.intersection(*worlds)
        uncertain = set.union(*worlds) - certain
        per_world = [set.union({"always"}, *(rules[k] for k in w)) for w in worlds]
        must = set.intersection(*per_world)
        selection = select_applicability(view, task, catalog=index)
        assert set(selection["intent_ids"]) == certain
        assert set(selection["trace"]["possible_intent_ids"]) == uncertain
        assert set(selection["selected_ids"]) == {"boundary:" + k for k in must}
        assert set(selection["possible_ids"]) == {"boundary:" + k for k in set.union(*per_world) - must}
        for marker in ("ink", "cord", "shared", "always", "plain"):
            verdict = check_applicability(view, task, marker, catalog=index)["verdict"]
            assert verdict == ("block" if marker in must else "needs_review" if uncertain else "allow")


@pytest.mark.parametrize("joiner", [" and ", "以及", "和"])
@pytest.mark.parametrize("reverse", [False, True])
def test_coordinated_actions_bind_only_their_own_objects(joiner, reverse):
    actions = (("stamp", "盖章"), ("file", "归档"))
    objects = (("card", "卡片"), ("slip", "单据"))
    pairs = list(itertools.product(actions, objects))
    index = catalog(*(card(action + "_" + obj, action, obj, ["boundary:" + action + "_" + obj],
                           action_aliases=[zh_action], object_aliases=[zh_obj])
                      for (action, zh_action), (obj, zh_obj) in (reversed(pairs) if reverse else pairs)))
    view = resolve_view(workspace(*(rule(action + "_" + obj, guard=f'deny_any: ["{action}_{obj}"]')
                                    for (action, _), (obj, _) in pairs)))
    language = int(joiner != " and ")

    def phrase(pair):
        return " ".join(slot[language] for slot in pair)

    for first, last in itertools.product(pairs, repeat=2):
        clauses = [first, last]
        expected = {action[0] + "_" + obj[0] for action, obj in clauses}
        task = joiner.join(map(phrase, clauses))
        selected = select_applicability(view, task, catalog=index)
        assert set(selected["intent_ids"]) == expected
        assert set(selected["selected_ids"]) == {"boundary:" + key for key in expected}
        assert selected["unresolved"] == []
        for (action, _), (obj, _) in pairs:
            marker = action + "_" + obj
            result = check_applicability(view, task, marker, catalog=index)
            assert result["verdict"] == ("block" if marker in expected else "allow")


@pytest.mark.parametrize(("task", "wanted"), [
    ("stamp and file card", ["file_card", "stamp_card"]),
    ("stamp card and slip", ["stamp_card", "stamp_slip"]),
    ("stamp card and file slip or stamp slip", []),
    ("stamp card and file slip or stamp card", ["stamp_card"]),
])
def test_coordinated_shorthand_and_alternative_guarantees(task, wanted):
    index = catalog(*(card(a + "_" + o, a, o)
                      for a, o in itertools.product(("stamp", "file"), ("card", "slip"))))
    assert select_applicability(workspace(), task, catalog=index)["intent_ids"] == wanted


def test_conjunction_inside_a_catalog_alias_keeps_the_complete_name():
    index = catalog(card("form", "stamp", "card and file slip"),
                    card("small", "stamp", "card"), card("other", "file", "slip"))
    assert select_applicability(workspace(), "stamp card and file slip", catalog=index)["intent_ids"] == ["form"]


@pytest.mark.parametrize(("form", "either"), [
    ("lost or found card", " or "), ("收还是发卡", "还是"), ("凭证或者纸条", "或者"),
])
@pytest.mark.parametrize("other_site", ["", "archive", "museum"])
def test_scoped_choice_in_names_and_between_alternatives(form, either, other_site):
    sites = ("museum", "archive")
    cards = [card(site + str(i), "file", obj, ["boundary:" + site], domain=site)
             for site in sites for i, obj in enumerate((form, "parcel"))]
    view = resolve_view(workspace(*(rule(site, guard=f'deny_any: ["{site}"]') for site in sites)))
    for site, right, entries in itertools.product(sites, (0, 1), (cards, cards[::-1])):
        other = other_site or site
        header = other_site + ": " if other_site else ""
        task = site + ": file " + form + either + header + "file " + (form, "parcel")[right]
        worlds = {(site + "0", site), (other + str(right), other)}
        for marker in sites:
            result = check_applicability(view, task, marker, catalog=catalog(*entries))
            confirmed = {k for k, _ in worlds} if len(worlds) == 1 else set()
            common_sites = {site} if site == other else set()
            assert set(result["intent_ids"]) == confirmed
            assert set(result["trace"]["possible_intent_ids"]) == {k for k, _ in worlds} - confirmed
            assert set(result["selected_ids"]) == {"boundary:" + s for s in common_sites}
            assert result["verdict"] == ("block" if marker in common_sites else "allow" if confirmed else "needs_review")


def test_scoped_choice_list_separators_cannot_create_a_catalog_name():
    names = ("card", "box", "tag", "card or file box", "lost, or found form")
    entries = catalog(*(card("form" + str(i), "file", name) for i, name in enumerate(names)))
    view = resolve_view(workspace())
    for task, expected in [
        ("either file card, file box, or file tag", {0, 1, 2}),
        ("file lost, or found form", {4}),
        ("either file lost, or found form, file box, or file tag", {1, 2, 4}),
    ]:
        result = select_applicability(view, task, catalog=entries)
        actual = set(result["intent_ids"]) | set(result["trace"]["possible_intent_ids"])
        assert actual == {"form" + str(i) for i in expected}
        assert result["intent_status"] == ("resolved" if len(expected) == 1 else "unclear")


@pytest.mark.parametrize("observed", [False, True])
def test_scoped_choice_alias_from_another_domain_cannot_hide_an_operator(observed):
    entries = catalog(card("stamp", "stamp", "card", ["boundary:ink"], domain="museum"),
                      card("file", "file", "slip", ["boundary:clay"], domain="museum"),
                      card("bind", "bind", "card or file slip", ["boundary:dye"]))
    view = resolve_view(workspace(rule("ink"), rule("clay"), rule("dye")))
    for domain, action, expected, possible in [
        ("museum", "stamp", [], ["file", "stamp"]), ("archive", "bind", ["bind"], []),
    ]:
        task = action + " card or file slip"
        context = TaskIntent(domain=domain) if observed else None
        result = check_applicability(view, task if observed else domain + ": " + task, "blot",
                                     catalog=entries, intent=context)
        assert result["intent_ids"] == expected and result["trace"]["possible_intent_ids"] == possible
        assert result["verdict"] == ("block" if expected else "needs_review")


@pytest.mark.parametrize("scope", ["task", "host"])
def test_scoped_choice_unknown_alternative_has_no_domain_wide_candidates(scope):
    entries = catalog(card("known", "stamp", "card", ["boundary:ink"]),
                      card("unrelated", "file", "slip", ["boundary:ink"]))
    view = resolve_view(workspace(rule("ink")))
    for first, second in itertools.permutations(("stamp card", "watch clouds")):
        task = ("archive: " if scope == "task" else "") + first + " or " + second
        result = check_applicability(view, task, "blot", catalog=entries,
                                     intent=TaskIntent(domain="archive") if scope == "host" else None)
        assert result["intent_ids"] == result["selected_ids"] == []
        assert result["trace"]["possible_intent_ids"] == ["known"]
        assert result["possible_ids"] == ["boundary:ink"] and result["verdict"] == "needs_review"


def test_scoped_choice_keeps_standalone_host_domain_as_a_review_hint():
    entries = catalog(card("stamp", "stamp", "card", ["boundary:ink"]), card("file", "file", "slip"))
    result = check_applicability(workspace(rule("ink")), "check today's inventory", "blot",
                                 catalog=entries, intent=TaskIntent(domain="archive"))
    assert result["intent_ids"] == result["selected_ids"] == []
    assert result["trace"]["possible_intent_ids"] == ["file", "stamp"]
    assert result["unresolved"] == ["ambiguous_intent", "unresolved_intent"]
    assert result["verdict"] == "needs_review"


@pytest.mark.parametrize("operator", [" or ", " and "])
def test_scoped_choice_domain_word_in_object_does_not_override_header(operator):
    entries = catalog(card("fold", "fold", "slip", ["boundary:ink"]),
                      card("stamp", "stamp", "depot pass", ["boundary:clay"]),
                      card("other", "stamp", "depot pass", ["boundary:ink"], domain="depot"))
    view = resolve_view(workspace(rule("ink"), rule("clay")))
    for local in ("", "depot: "):
        task = "archive: fold slip" + operator + local + "stamp depot pass"
        selected = {"boundary:ink"} if local else {"boundary:ink", "boundary:clay"} if operator == " and " else set()
        result = check_applicability(view, task, "blot", catalog=entries)
        assert set(result["selected_ids"]) == selected
        assert result["verdict"] == ("block" if selected else "needs_review")


@pytest.mark.parametrize("first", ["museum", "library"])
@pytest.mark.parametrize("override", ["", "museum", "library"])
def test_coordinated_requests_preserve_explicit_domain_prefix(first, override):
    sites = ("museum", "library")
    actions = (("stamp", "card"), ("file", "slip"))
    cards = [card(site + "_" + action, action, obj, ["boundary:" + site + "_" + action], domain=site)
             for site in sites for action, obj in actions]
    view = resolve_view(workspace(*(rule(item["id"], guard=f'deny_any: ["{item["id"]}"]') for item in cards)))
    second = override + ": " if override else ""
    task = first + ": stamp card and " + second + "file slip"
    wanted = {first + "_stamp", (override or first) + "_file"}
    for item in cards:
        result = check_applicability(view, task, item["id"], catalog=catalog(*cards))
        assert set(result["intent_ids"]) == wanted
        assert result["verdict"] == ("block" if item["id"] in wanted else "allow")
        assert "task:domain" in result["trace"]["intent_signals"][(override or first) + "_file"]


@pytest.mark.parametrize(("first_action", "first_object", "other_action", "other_object", "joiner"), [
    ("裁", "和纸", "印", "信封", "以及"),
    ("cut", "salt and pepper card", "file", "slip", " and "),
    ("打磨", "和平牌", "印", "信封", "和"),
    ("print and seal", "card", "file", "slip", " and "),
    ("裁和印", "纸", "装订", "信封", "以及"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_conjunction_in_alias_protects_only_that_occurrence(first_action, first_object, other_action,
                                                            other_object, joiner, reverse):
    cards = [card("pair" + str(i), action, obj)
             for i, (action, obj) in enumerate(itertools.product((first_action, other_action),
                                                                 (first_object, other_object)))]
    space = " " if joiner == " and " else ""
    parts = [first_action + space + first_object, other_action + space + other_object]
    task = joiner.join(reversed(parts) if reverse else parts)
    selected = select_applicability(workspace(), task, catalog=catalog(*cards))
    assert selected["intent_ids"] == ["pair0", "pair3"]
    assert selected["unresolved"] == []


def test_candidate_blind_plan_and_replay_of_independent_guard_outcomes():
    ws = workspace(rule("ink"), rule("house", scope="global", guard='deny_any: ["rough"]'))
    view = resolve_view(ws)
    plan = select_applicability(view, "stamp card", catalog=CATALOG)
    assert plan["intent_ids"] == ["stamp_card"]
    assert plan["selected_ids"] == ["boundary:house", "boundary:ink"]
    assert plan["trace"]["rule_reasons"]["boundary:ink"] == ["intent:stamp_card"]
    assert plan["trace"]["intent_signals"]["stamp_card"] == ["task:action", "task:object"]
    for candidate, waiver in itertools.product(("repair box", "blot", "rough"), ((), ("curator",))):
        result = check_applicability(view, "stamp card", candidate, catalog=CATALOG, exceptions=waiver)
        for key in ("intent_status", "intent_ids", "selected_ids", "possible_ids", "memory_ids", "unresolved"):
            assert result[key] == plan[key]
        assert result["trace"]["candidate"] == {
            "characters": len(candidate), "sha256": hashlib.sha256(candidate.encode()).hexdigest()}
        assert result["verdict"] == ("block" if not waiver and candidate in {"blot", "rough"} else "allow")
        applied = result["execution"]["exceptions_applied"]
        assert [item["id"] for item in applied] == (plan["selected_ids"] if waiver else [])
        assert all(item["exceptions"] == ["curator"] for item in applied)
        assert "private-path" not in json.dumps(result)
        assert result == check_applicability(view, "stamp card", candidate, catalog=CATALOG, exceptions=waiver)


def test_neutral_ambiguous_outside_and_explicit_abstention():
    ws = workspace(rule("ink"), rule("house", scope="global", guard='deny_any: ["rough"]'))
    for task, host, diagnosis, intents, verdict in [
        ("repair box", None, "resolved", ["repair_box"], "allow"),
        ("unknown", None, "unclear", [], "needs_review"),
        ("archive", None, "unclear", [], "needs_review"),
        ("stamp card", TaskIntent(out_of_scope=True), "out_of_scope", [], "allow"),
        ("stamp card", TaskIntent(uncertain=True), "unclear", [], "needs_review"),
        ("stamp card", TaskIntent(confirmed_intent_ids=["repair_box"]), "resolved", ["repair_box"], "allow"),
        ("unknown", TaskIntent(confirmed_intent_ids=["stamp_card"], uncertain=True), "unclear", ["stamp_card"], "block"),
        ("unknown", TaskIntent(confirmed_intent_ids=["repair_box"], possible_intent_ids=["stamp_card"]),
         "unclear", ["repair_box"], "needs_review"),
    ]:
        result = check_applicability(ws, task, "blot", catalog=CATALOG, intent=host)
        assert (result["intent_status"], result["intent_ids"], result["verdict"]) == (diagnosis, intents, verdict)
        assert check_applicability(ws, task, "rough", catalog=CATALOG, intent=host)["verdict"] == "block"
    uncertain = check_applicability(ws, "archive", "clean", catalog=CATALOG)
    assert uncertain["trace"]["possible_intent_ids"] == ["repair_box", "stamp_card"]
    assert uncertain["possible_ids"] == ["boundary:ink"]


def test_whole_phrase_compounds_domains_and_multiple_tasks():
    ws = workspace(rule("ink"), rule("museum"))
    second = card("museum_stamp", "stamp", "card", ["boundary:museum"], domain="museum")
    sticker = card("card_sheet", "stamp", "card sheet")
    named = catalog(STAMP, REPAIR, second, sticker)
    def classify(task, intent=None):
        return select_applicability(ws, task, catalog=named, intent=intent)

    assert not classify("postcard rubberstamp")["intent_ids"]
    assert not classify("stamp card")["intent_ids"]
    assert classify("stamp card")["possible_ids"] == ["boundary:ink", "boundary:museum"]
    assert classify("stacks: stamp card")["intent_ids"] == ["stamp_card"]
    assert classify("stamp card", TaskIntent(domain="museum"))["intent_ids"] == ["museum_stamp"]
    assert classify("stamp card sheet")["intent_ids"] == ["card_sheet"]
    assert classify("repair box; then stamp card at the museum")["intent_ids"] == ["museum_stamp", "repair_box"]
    assert classify('repair box; "stamp card"')["intent_ids"] == ["repair_box"]
    assert classify("不要给借阅卡盖章；repair box")["intent_ids"] == ["repair_box"]
    assert classify("给借阅卡盖章")["intent_ids"] == ["stamp_card"]
    assert not classify("please scan card")["intent_ids"]


def test_host_confirmed_exact_ids_scope_and_supporting_memory():
    records = [rule("ink"), rule("label", scope="shelf"),
               'fact color { claim: "Fictional shade." scope: shelf evidence { source: synthetic quote: "Teal." } }']
    ws = workspace(*records)
    index = catalog(STAMP, REPAIR, card("label", "mark", "shelf", ["boundary:label"]))
    observed = TaskIntent(scopes=["shelf"], confirmed_rule_ids=["boundary:label"], provenance="host-v1")
    result = check_applicability(ws, "stamp card", "blot", catalog=index, intent=observed)
    assert result["intent_ids"] == [] and result["selected_ids"] == ["boundary:label"]
    assert result["memory_ids"] == ["fact:color"]
    assert result["trace"]["provenance"] == "host-v1"
    assert result["execution"]["violations"] == ["boundary:label"]
    assert result["trace"]["rule_reasons"]["boundary:label"] == ["host:confirmed_rule", "host:scope"]
    scoped = check_applicability(ws, "unfamiliar", "blot", intent=TaskIntent(scopes=["shelf"]))
    assert scoped["verdict"] == "block" and scoped["selected_ids"] == ["boundary:label"]


def test_uncovered_rule_is_an_explicit_candidate_and_guard_roles_are_distinct():
    ws = workspace(rule("ink"), rule("season", guard='when_any: ["summer"] require_any: ["sunrise"]'))
    unrelated = check_applicability(ws, "repair box", "summer sunrise", catalog=CATALOG)
    assert unrelated["verdict"] == "needs_review" and unrelated["possible_ids"] == ["boundary:season"]
    selected = check_applicability(ws, "repair box in summer", "blank", catalog=CATALOG)
    assert selected["execution"]["violations"] == ["boundary:season"]
    assert selected["trace"]["rule_reasons"]["boundary:season"] == ["task:when_any"]
    review = check_applicability(ws, "repair box near midsummer", "sunrise", catalog=CATALOG)
    assert review["verdict"] == "needs_review" and not review["selected_ids"]
    claimed = check_applicability(ws, "stamp card, curator", "blot", catalog=CATALOG)
    assert claimed["verdict"] == "block" and claimed["execution"]["exceptions_applied"] == []
    absent = check_applicability(ws, "repair box", "clear", catalog=CATALOG, exceptions=["fictional_unregistered"])
    assert "fictional_unregistered" not in json.dumps(absent)


@pytest.mark.parametrize("mode", ["report", "quarantine", "strict"])
def test_selection_rejects_ineligible_references_without_source_disclosure(mode):
    hidden = "secret_print"
    ws = workspace(rule(hidden, extra="access_policy { readers: [keeper] }"),
                   rule("old", status="retracted"),
                   rule("global", scope="global", guard='deny_any: ["rough"]'), mode=mode)
    named = catalog(card("unpublishable_card", "stamp", "card", ["boundary:" + hidden]))
    for intent in (None, TaskIntent(confirmed_rule_ids=["boundary:" + hidden]),
                   TaskIntent(confirmed_rule_ids=["boundary:old"]),
                   TaskIntent(confirmed_rule_ids=["boundary:missing"])):
        for candidate, expected in (("clear", "needs_review"), ("rough", "block")):
            result = check_applicability(ws, "stamp card", candidate, catalog=named, intent=intent)
            assert result["verdict"] == expected
            assert result["selected_ids"] == ["boundary:global"]
            body = json.dumps(result)
            assert all(marker not in body for marker in (hidden, "boundary:old", "unpublishable_card",
                                                        "private-path", "boundary:missing", "keeper"))


def test_blocked_view_has_no_publishable_decision_and_malformed_catalog_fails():
    ws = workspace(rule("dup"), rule("dup"), mode="quarantine")
    result = check_applicability(ws, "repair box", "rough", catalog=CATALOG)
    assert result["verdict"] == "needs_review" and "compiler_error" in result["unresolved"]
    assert not result["needs_intent_resolution"] and result["applicability_status"] == "incomplete"
    assert result["selected_ids"] == result["intent_ids"] == result["execution"]["exceptions_applied"] == []
    with pytest.raises(ValueError):
        select_applicability(ws, "repair", catalog=catalog(STAMP, STAMP))
    with pytest.raises(TypeError):
        check_applicability(ws, "repair", "", intent={"out_of_scope": True})


def test_semantic_ambiguity_is_separate_from_coverage_or_execution_failures():
    ws = workspace(rule("ink"))
    for task in ("archive", "repair box; handle something else"):
        result = check_applicability(ws, task, "clear", catalog=CATALOG)
        assert result["intent_status"] == "unclear" and result["needs_intent_resolution"]
    stale = catalog(card("missing", "stamp", "letter", ["boundary:unavailable"]), STAMP)
    result = check_applicability(ws, "stamp letter", "clear", catalog=stale)
    assert (result["intent_status"], result["applicability_status"], result["needs_intent_resolution"]) == (
        "resolved", "incomplete", False)
    assert result["verdict"] == "needs_review" and result["intent_ids"] == []
    hidden = workspace(rule("ink", extra="access_policy { readers: [keeper] }"))
    neutral = check_applicability(hidden, "repair box", "clear", catalog=CATALOG)
    assert neutral["intent_ids"] == ["repair_box"] and neutral["verdict"] == "needs_review"
    assert not neutral["needs_intent_resolution"] and "boundary:ink" not in json.dumps(neutral)
    mixed = check_applicability(ws, "stamp card; unknown second task", "blot", catalog=CATALOG)
    assert mixed["intent_status"] == "unclear" and mixed["verdict"] == "block"


@pytest.mark.parametrize("task", [
    "repair box instead of stamp card",
    "repair box rather than stamp card",
    "instead of stamp card, repair box",
    "修盒子而不是盖章借阅卡",
    "修盒子而非盖章借阅卡",
])
def test_rejected_alternative_cannot_activate_a_catalog_rule_or_source_alias(task):
    restore = card("repair_box", "repair", "box", action_aliases=["修"], object_aliases=["盒子"])
    records = workspace(rule("ink"), rule("extra", extra='aliases: ["stamp card", "借阅卡"]'))
    result = check_applicability(records, task, "blot", catalog=catalog(STAMP, restore))
    assert result["intent_ids"] == ["repair_box"]
    assert result["selected_ids"] == []
    # The unclassified source rule still needs review.
    assert result["possible_ids"] == ["boundary:extra"] and result["verdict"] == "needs_review"


@pytest.mark.parametrize("joiner", [" or ", " 或者 ", " 还是 "])
def test_open_choice_does_not_confirm_both_branches(joiner):
    ws = workspace(rule("ink"), rule("house", scope="global", guard='deny_any: ["rough"]'))
    for first, second in (("stamp card", "repair box"), ("repair box", "stamp card")):
        result = check_applicability(ws, first + joiner + second, "blot", catalog=CATALOG)
        assert result["intent_status"] == "unclear" and result["intent_ids"] == []
        assert result["possible_ids"] == ["boundary:ink"]
        assert result["trace"]["possible_intent_ids"] == ["repair_box", "stamp_card"]
        assert result["verdict"] == "needs_review"
        assert check_applicability(ws, first + joiner + second, "rough", catalog=CATALOG)["verdict"] == "block"
    same = check_applicability(ws, "stamp card" + joiner + "stamp card", "blot", catalog=CATALOG)
    assert same["intent_ids"] == ["stamp_card"] and same["verdict"] == "block"


def test_open_choice_with_unknown_or_uncatalogued_branch_preserves_scope_of_uncertainty():
    ws = workspace(rule("ink"), rule("other", extra='aliases: ["blue token", "green token"]'))
    result = check_applicability(ws, "repair box; stamp card or draw a blue token", "blot", catalog=CATALOG)
    assert result["intent_ids"] == ["repair_box"]
    assert result["selected_ids"] == []
    assert result["possible_ids"] == ["boundary:ink", "boundary:other"]
    assert result["verdict"] == "needs_review"
    both = check_applicability(ws, "draw blue token or copy green token", "blot", catalog=CATALOG)
    assert both["selected_ids"] == ["boundary:other"] and both["verdict"] == "block"


def test_shared_constraint_of_alternatives_executes_while_the_artifact_is_unknown():
    index = catalog(STAMP, card("repair_box", "repair", "box", ["boundary:ink"]))
    result = check_applicability(workspace(rule("ink")), "stamp card or repair box", "blot", catalog=index)
    assert result["intent_status"] == "unclear" and result["intent_ids"] == []
    assert result["selected_ids"] == ["boundary:ink"] and result["verdict"] == "block"


def test_two_way_choice_agrees_with_an_independent_possible_worlds_model():
    refs = ("boundary:ink", "boundary:paper")
    options = [set(), {refs[0]}, {refs[1]}, set(refs)]
    view = resolve_view(workspace(rule("ink"), rule("paper")))
    for left, right in itertools.product(options, repeat=2):
        catalog_ = catalog(card("stamp_card", "stamp", "card", sorted(left)),
                           card("repair_box", "repair", "box", sorted(right)),
                           card("wash_tin", "wash", "tin", refs))
        worlds = [("stamp card", left), ("repair box", right), ("draw globe", set())]
        for (a, rules_a), (b, rules_b) in itertools.product(worlds, repeat=2):
            result = check_applicability(view, f"{a} or {b}", "blot", catalog=catalog_)
            common = rules_a & rules_b
            assert set(result["selected_ids"]) == common
            assert set(result["possible_ids"]) == (rules_a | rules_b) - common
            assert (result["verdict"] == "block") == bool(common)


@pytest.mark.parametrize("task", [
    "Either stamp card, repair box, or wash tin.",
    "Repair box (instead of washing inventory) or stamp card.",
    "Repair box (rather than wash a tin (in storage)) or stamp card.",
])
def test_list_and_parenthetical_choices_keep_their_undecided_rules(task):
    index = catalog(STAMP, REPAIR, card("wash_tin", "wash", "tin"))
    result = check_applicability(workspace(rule("ink")), task, "blot", catalog=index)
    assert result["intent_ids"] == [] and result["selected_ids"] == []
    assert result["possible_ids"] == ["boundary:ink"] and result["verdict"] == "needs_review"


def test_obligation_shared_across_objects_and_unresolved_domains():
    cards = [card(f"{domain}_{artifact}", action, artifact, ["boundary:ink"], domain=domain)
             for domain in ("archive", "museum") for action, artifact in (("stamp", "card"), ("mark", "tag"))]
    result = check_applicability(workspace(rule("ink")), "stamp card or mark tag", "blot", catalog=catalog(*cards))
    assert result["intent_ids"] == [] and result["intent_status"] == "unclear"
    assert result["selected_ids"] == ["boundary:ink"] and result["verdict"] == "block"
