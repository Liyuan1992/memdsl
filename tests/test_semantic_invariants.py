"""Finite model checks of relation, lifecycle and pagination contracts."""

from datetime import date
from itertools import product
import json

from memdsl.compiler import CompiledEdge, _canonical_cycle_path, _cyclic_components, compile_workspace
from memdsl.compliance import check_compliance
from memdsl.graph import trace_memory
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.policy import declaration_content_hash, deterministic_sample_bucket
from memdsl.query import build_evidence_pack
from memdsl.serving import build_resolved_list
from memdsl.view import ViewContext, resolve_view


def _compiled(source):
    workspace = Workspace(schema_version="memdsl.workspace.v2")
    workspace.add_document(parse_text(source, file="<fiction.mem>"))
    return compile_workspace(workspace)


def _context(compiled, mode):
    return ViewContext(compiled.source_fingerprint, date(2026, 1, 1),
                       enforcement_mode=mode)


def _reachable(edges):
    closure = set(edges)
    while True:
        extended = closure | {
            (a, d) for a, b in closure for c, d in closure if b == c
        }
        if extended == closure:
            return closure
        closure = extended


def check_revision_components(size):
    nodes = [f"fact:v{i}" for i in range(size)]
    pairs = list(product(nodes, repeat=2))
    all_edges = {
        (a, b): CompiledEdge(f"{a}-{b}", a, "supersedes", b, b, "resolved", "<fiction.mem>", 1, 0)
        for a, b in pairs
    }
    for flags in product((False, True), repeat=len(pairs)):
        pairs_present = {pair for pair, exists in zip(pairs, flags) if exists}
        edges = tuple(all_edges[pair] for pair in pairs if pair in pairs_present)
        paths = _reachable(pairs_present)
        expected = {
            frozenset(b for b in nodes if (a, b) in paths and (b, a) in paths)
            for a in nodes if (a, a) in paths
        }
        components = _cyclic_components(edges)
        assert set(components) == expected, pairs_present
        for component in components:
            witness = _canonical_cycle_path(component, edges)
            assert witness[0] == witness[-1] == min(component)
            assert set(zip(witness, witness[1:])) <= pairs_present


def test_revision_components_and_cycle_witnesses_match_transitive_closure():
    check_revision_components(3)


def test_revision_authority_matches_transitive_closure():
    names = ("apple", "pear")
    pairs = list(product(names, repeat=2))
    for statuses in product(("active", "candidate"), repeat=2):
        active = {name for name, status in zip(names, statuses) if status == "active"}
        for labels in product(("", "supersedes", "revision_of"), repeat=4):
            edges = dict(zip(pairs, labels))
            source = []
            for name, status in zip(names, statuses):
                fields = []
                for kind in ("supersedes", "revision_of"):
                    targets = [b for (a, b), k in edges.items() if a == name and k == kind]
                    if targets:
                        fields.append(f"{kind}: [{', '.join(targets)}]")
                source.append(
                    f'fact {name} {{ claim: "{name}" status: {status} '
                    + "relations { " + " ".join(fields) + " } }"
                )
            compiled = _compiled("\n".join(source))
            active_edges = {pair for pair, kind in edges.items() if kind and pair[0] in active}
            active_paths = _reachable(active_edges)
            expected = {
                ("fact:" + a, "fact:" + b)
                for a, b in active_edges
                if edges[a, b] == "supersedes" and (b, a) not in active_paths
            }
            actual = {(e.source_id, e.target_id) for e in compiled.authoritative_supersedes}
            assert actual == expected, (edges, statuses)


def test_view_lanes_partition_source_occurrences():
    statuses = ("active", "candidate", "archived", "retracted", "superseded")
    for first, second in product(statuses, repeat=2):
        for conflicting_id in (True, False):
            second_name = "apple" if conflicting_id else "pear"
            compiled = _compiled(
                f'fact apple {{ claim: "Apple." status: {first} '
                'evidence { source: fiction quote: "Apple." } }\n'
                f'fact {second_name} {{ claim: "Pear." status: {second} '
                'evidence { source: fiction quote: "Pear." } }'
            )
            for mode in ("report", "quarantine", "strict"):
                view = resolve_view(compiled, _context(compiled, mode))
                lanes = (view.authoritative, view.provisional, view.quarantined, view.excluded)
                assert sorted(id(d) for lane in lanes for d in lane) == sorted(
                    id(d) for d in compiled.declarations)
                assert all(d.status == "active" for d in view.authoritative)
                assert all(d.status == "candidate" for d in view.provisional)
                assert view.blocked == (conflicting_id and mode != "report")


def test_query_conflicts_join_exact_selected_declarations():
    # Both kinds can have the same bare name. One, both, or neither may match.
    kinds = ("fact", "goal")
    for states in product(("absent", "hit", "miss"), repeat=2):
        existing = {"%s:pear" % k for k, state in zip(kinds, states) if state != "absent"}
        selected = {"%s:pear" % k for k, state in zip(kinds, states) if state == "hit"}
        targets = ["pear", "fact:pear", "goal:pear", "state:pear", "missing"]
        declarations = [
            f'{kind} pear {{ claim: "{("cobalt" if state == "hit" else "rose")}" }}'
            for kind, state in zip(kinds, states) if state != "absent"
        ]
        quoted = ", ".join(json.dumps(ref) for ref in targets)
        declarations.append(
            f'fact apple {{ claim: "cobalt" relations {{ conflicts_with: [{quoted}] }} }}')
        pack = build_evidence_pack(_compiled("\n".join(declarations)), "cobalt")
        expected = []
        for ref in targets:
            candidates = existing if ref == "pear" else existing.intersection({ref})
            if len(candidates) == 1 and candidates <= selected:
                expected.append(ref)
        assert [target for _, target in pack.conflicts] == expected, states


def test_filtered_conflicts_respect_module_visibility_and_reference_order():
    workspace = Workspace(schema_version="memdsl.workspace.v2", linking_visibility="strict")
    workspace.add_document(parse_text(
        'module fruit\nfact hidden { claim: "cobalt" }', file="<fruit.mem>"))
    workspace.add_document(parse_text(
        'module colors\nfact lilac { claim: "cobalt" }\nfact azure { claim: "cobalt" }\n'
        'fact slate { claim: "cobalt" relations { conflicts_with: [lilac, hidden, azure, lilac] } }',
        file="<colors.mem>"))
    pack = build_evidence_pack(compile_workspace(workspace), "cobalt")
    assert [(source.name, ref) for source, ref in pack.conflicts] == [
        ("slate", "lilac"), ("slate", "azure"), ("slate", "lilac")]


def test_v2_list_continuations_advance_or_report_budget_exhaustion():
    for word in ("peach", "桃"):
        source = "\n".join(
            f'fact {name} {{ claim: "{word * 165}" '
            'evidence { source: fiction quote: "Peach." } }'
            for name in ("apple", "pear", "plum"))
        compiled = _compiled(source)
        view = resolve_view(compiled, _context(compiled, "quarantine"))
        expected = ["fact:apple", "fact:pear", "fact:plum"]
        for budget, limit in product(range(1024, 3585, 128), (1, 3)):
            cursor = None
            returned = []
            for page_number in range(len(expected) + 1):
                page = build_resolved_list(view, max_bytes=budget, cursor=cursor, limit=limit)
                serialized = json.dumps(page, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                assert len(serialized.encode("utf-8")) <= budget
                if page["status"] == "budget_limited":
                    assert page["completeness"] == "incomplete" and not page.get("next_cursor")
                    break
                assert page["status"] == "ok"
                returned.extend(item["id"] for item in page["items"])
                assert returned == expected[:len(returned)]
                next_cursor = page["next_cursor"]
                if next_cursor is None:
                    assert returned == expected
                    break
                assert page["returned_items"] > 0 and next_cursor != cursor, (budget, page_number)
                cursor = next_cursor
            else:
                raise AssertionError("more pages than items")


def test_trace_continuations_make_progress_within_byte_budget():
    compiled = _compiled(
        'fact apple { claim: "Apple." relations { supports: pear } }\n'
        'fact pear { claim: "Pear." relations { supports: apple } }')
    for budget in range(1024, 4097, 32):
        cursor = None
        nodes = set()
        edges = set()
        for _ in range(5):
            try:
                page = trace_memory(compiled, ["fact:apple"], max_bytes=budget, cursor=cursor)
            except ValueError as exc:
                assert "increase the budget" in str(exc)
                break
            serialized = json.dumps(page, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            assert len(serialized.encode("utf-8")) <= budget
            new_nodes = {item["id"] for item in page["nodes"]}
            new_edges = {
                item["edge_id"] for group in ("tree_edges", "back_edges", "cross_edges")
                for item in page[group]}
            assert not (nodes & new_nodes or edges & new_edges)
            nodes.update(new_nodes)
            edges.update(new_edges)
            next_cursor = page["next_cursor"]
            if next_cursor is None:
                assert nodes == {"fact:apple", "fact:pear"} and len(edges) == 2
                break
            assert new_nodes or new_edges
            assert next_cursor != cursor
            cursor = next_cursor
        else:
            raise AssertionError("more pages than nodes and edges")


def test_compliance_verdict_composes_independently_of_rule_order():
    guards = {
        "pass": 'guard { deny_any: ["rose"] }',
        "unknown": "",
        "violate": 'guard { deny_any: ["peach"] }',
    }
    for outcomes in product(guards, repeat=3):
        source = "\n".join(
            f'boundary rule{i} {{ rule: "Fruit." scope: global force: hard {guards[value]} '
            'evidence { source: fiction quote: "Fruit." } }'
            for i, value in enumerate(outcomes)
        )
        result = check_compliance(_compiled(source), "Check fruit", "Fresh peach")
        expected = "block" if "violate" in outcomes else "needs_review" if "unknown" in outcomes else "allow"
        assert len(result.applicable_must) == len(outcomes)
        assert result.verdict == expected, outcomes


def test_canonical_content_and_sample_survive_source_formatting():
    from itertools import permutations

    parts = ('claim: "peach"', 'status: candidate', 'evidence { source: fiction quote: "peach" }')
    signatures = set()
    for fields in permutations(parts):
        for separator in (" ", "\n  ", "\n# fruit\n"):
            declaration = _compiled("fact fruit { " + separator.join(fields) + " }").declarations[0]
            digest = declaration_content_hash(declaration)
            bucket = deterministic_sample_bucket(digest, "0" * 64)
            assert 0 <= bucket < 100
            signatures.add((digest, bucket))
    assert len(signatures) == 1
