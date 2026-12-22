from dataclasses import replace
from random import Random

import pytest

from memdsl.evidence import (
    EvidenceKey, Measurements, branch_membership, group_by_source, plan_batches,
)


def test_source_grouping_obeys_original_membership_and_delivery_limits():
    parts = ((0, 1), (2, 3))
    grouped = ((0, 2), (1, 3))

    def group(stats, original=parts):
        return group_by_source("abab", batch_size=2, original=original,
                               measure=lambda plan: (12, 25, 13) if plan == parts else stats)

    assert group((10, 24, 13)) == grouped
    for invalid in (None, (12, 20, 10), (10, 25, 12), (10, 24, 14)):
        assert group(invalid) is None
    with pytest.raises(ValueError):
        group((-1, 12, 14))
    with pytest.raises(ValueError):
        group((8, 15, 10), ((0, 1), (1, 3)))
    with pytest.raises(ValueError):
        group_by_source("abab", batch_size=0, original=parts, measure=lambda p: None)


def test_alternates_checked_without_recursion():
    nodes = {str(i): str(i - 1) if i else None for i in range(5000)}
    nodes["alternative"] = "2"
    assert branch_membership(nodes, "alternative") == {"alternative", "0", "1", "2"}
    assert len(branch_membership(nodes, "4999")) == 5000


@pytest.mark.parametrize("mapping, head", [
    ({"a": None}, "b"), ({"a": "a"}, "a"), ({"a": "b"}, "a"),
    ({"a": None, "b": "b"}, "a"), ({"a": None, "b": "missing"}, "a"),
    ({"a": None, "b": []}, "a"), ({"": None}, ""),
])
def test_every_disconnected_component_must_be_valid(mapping, head):
    with pytest.raises(ValueError):
        branch_membership(mapping, head)


def layout(names, groups, *, limit=100, transform=lambda _b, m: m, keys=None):
    if keys is None:
        keys = {i: EvidenceKey(name, name, 10) for i, name in enumerate(names)}

    def weight(b):
        value = 10 * len({names[i] for i in b})
        return value, value

    def measure(b):
        size = weight(b)[0] + len(b)
        return transform(b, Measurements(size, size, size))

    return plan_batches(groups, keys, weight=weight, measure=measure, max_characters=limit)


def test_non_contiguous_input_and_hard_limits():
    rows = ((1, 2), (4, 5))
    names = "xabyab"
    keys = {i: EvidenceKey(names[i], names[i], 10) for i in (1, 2, 4, 5)}
    result = layout(names, rows, keys=keys)
    assert result.batches == ((1, 4), (2, 5))
    assert (result.evidence_before, result.evidence_after) == (40, 20)
    assert (result.delivery_before, result.delivery_after) == (44, 24)
    assert layout(names, rows, keys=keys, limit=9) is None
    for transform in (lambda b, m: None if b in rows else m,
                      lambda b, m: m if b in rows else None,
                      lambda b, m: m if b in rows else replace(m, delivery_bytes=23),
                      lambda b, m: m if b in rows else replace(m, characters=23),
                      lambda b, m: m if b in rows else replace(m, content_bytes=22)):
        assert layout(names, rows, keys=keys, transform=transform) is None


def test_inseparable_context_and_invalid_costs():
    rows = ((0, 1), (2, 3))
    names = "abab"
    keys = {i: EvidenceKey(name, "same", 10) for i, name in enumerate(names)}
    assert layout(names, rows, keys=keys) is None
    with pytest.raises(ValueError):
        layout(names, rows, keys={**keys, 0: EvidenceKey("a", "other", 10)})
    with pytest.raises(ValueError):
        layout(names, rows, transform=lambda b, m: replace(m, content_bytes=-1))
    with pytest.raises(ValueError):
        layout(names, rows, limit=True)


@pytest.mark.parametrize("groups", [(), ((),), ((0, 1), (1, 2)), ((1, 0), (2, 3)),
                                    ((-1, 0), (1, 2)), ((0, 1), (2,)), ((0, True), (2, 3))])
def test_partition_must_be_exact(groups):
    with pytest.raises(ValueError):
        layout("abab", groups)


def test_permutations_preserve_all_members_and_existing_context_neighbors():
    rng = Random(752)
    changed = 0
    for _ in range(100):
        groups = []
        at = 0
        for _ in range(rng.randint(2, 8)):
            n = rng.randint(1, 5)
            groups.append(tuple(range(at, at + n)))
            at += n
        names = rng.choices("abcdef", k=at)
        proposal = layout(names, groups)
        if proposal is None:
            continue
        changed += 1
        assert sorted(map(len, groups)) == sorted(map(len, proposal.batches))
        assert sorted(i for b in proposal.batches for i in b) == list(range(at))
        assert proposal.delivery_after < proposal.delivery_before
        for group in groups:
            for name in set(names[i] for i in group):
                prior = {i for i in group if names[i] == name}
                assert any(prior <= set(batch) for batch in proposal.batches)
    assert changed > 0
