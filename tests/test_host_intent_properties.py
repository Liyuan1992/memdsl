"""A confirmed activity cannot also be an unresolved alternative."""

from itertools import combinations, permutations, product

from memdsl.applicability import TaskIntent, check_applicability
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.view import resolve_view


def test_host_intent_overlap_preserves_decisions_and_independent_uncertainty():
    known = ("print", "bind")
    universe = (*known, "unlisted")
    catalog = {
        "schema_version": "memdsl.intent_catalog.example.v1",
        "intents": [
            {"id": name, "domain": "archive", "action": name, "object": "book",
             "rule_ids": ["boundary:" + name]}
            for name in known
        ],
    }
    workspace = Workspace()
    for name in known:
        workspace.add_document(parse_text(f'''
            boundary {name} {{
              rule: "Avoid torn stock." scope: {name}
              guard {{ deny_any: ["tear"] }}
              evidence {{ source: synthetic quote: "Torn stock damages books." }}
            }}
        ''', file=name + ".mem"))
    view = resolve_view(workspace)

    def decide(confirmed, possible, uncertain, candidate):
        result = check_applicability(
            view, "prepare books", candidate, catalog=catalog,
            intent=TaskIntent(confirmed_intent_ids=confirmed, possible_intent_ids=possible,
                              uncertain=uncertain))
        # The receipt describes the submitted lists, including their ordering.
        result["trace"].pop("host_context_sha256")
        return result

    def subsets(values):
        return [subset for n in range(len(values) + 1) for subset in combinations(values, n)]

    for confirmed, possible, uncertain, candidate in product(
            subsets(universe)[1:], subsets(universe), (False, True), ("clean", "tear")):
        remaining = set(possible) - set(confirmed)
        expected = decide(confirmed, tuple(sorted(remaining)), uncertain, candidate)
        known_confirmed = set(known).intersection(confirmed)
        unknown = "unlisted" in set(confirmed).union(possible)
        review = bool(remaining or uncertain or unknown)
        assert expected["verdict"] == (
            "block" if candidate == "tear" and known_confirmed else
            "needs_review" if review else "allow")
        assert expected["intent_ids"] == sorted(known_confirmed)
        assert expected["trace"]["possible_intent_ids"] == sorted(remaining.intersection(known))
        assert ("ambiguous_intent" in expected["unresolved"]) == bool(remaining)
        assert ("host_uncertain" in expected["unresolved"]) == uncertain
        assert ("unavailable_reference" in expected["unresolved"]) == unknown
        for order in permutations(possible):
            # Repeat legal IDs inside both lists and reverse confirmation order.
            result = decide(confirmed[::-1] + confirmed[:1], order + order[:1], uncertain, candidate)
            assert result == expected, (confirmed, order, uncertain, candidate)
