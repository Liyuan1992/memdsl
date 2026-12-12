"""Properties of canonical witnesses used in revision-cycle diagnostics."""

from itertools import permutations, product

from memdsl.compiler import CompiledEdge, _canonical_cycle_path


def edge(source, target):
    return CompiledEdge(
        f"{source}->{target}", source, "revision_of", target, target,
        "resolved", "synthetic.mem", 1, 0,
    )


def test_canonical_witness_is_first_simple_cycle_or_documented_fallback():
    nodes = ("a", "b", "c")
    possible = tuple(product(nodes, repeat=2))
    walks = [
        ("a",) + middle + ("a",)
        for length in range(len(nodes))
        for middle in permutations(nodes[1:], length)
    ]
    for mask in range(1 << len(possible)):
        links = {pair for index, pair in enumerate(possible) if mask & (1 << index)}
        witnesses = [walk for walk in walks if all(x in links for x in zip(walk, walk[1:]))]
        expected = min(witnesses, default=nodes + ("a",))
        assert _canonical_cycle_path(frozenset(nodes), [edge(*pair) for pair in links]) == expected


def test_cycle_witness_search_has_bounded_membership_work_in_dense_dead_ends():
    class Node(str):
        calls = 0

        def __hash__(self):
            Node.calls += 1
            return super().__hash__()

    for size in (7, 8, 9, 10):
        nodes = tuple(Node(str(i)) for i in range(size))
        first, branch, last = nodes[0], nodes[1], nodes[-1]
        cluster = nodes[1:-1]
        links = [(first, branch), (branch, last), (last, first)]
        links.extend((a, b) for a in cluster for b in cluster if a != b)
        component = frozenset(nodes)
        edges = tuple(edge(a, b) for a, b in links)
        Node.calls = 0
        assert _canonical_cycle_path(component, edges) == (first, branch, last, first)
        # An iteration bound also catches factorial regressions on fast machines.
        assert Node.calls <= 12 * (len(nodes) + len(edges))
