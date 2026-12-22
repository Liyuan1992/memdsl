"""Structural checks and bounded grouping for evidence supplied by a host.

These helpers do not read a provider, select memories, interpret claims or
submit work. Supply eligible records only, with a separate call for each
authorization boundary. Preserve the unmodified source address on each row.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, FrozenSet, Hashable, Mapping, Optional, Sequence, Tuple


def branch_membership(parents: Mapping[str, Optional[str]], current: str) -> FrozenSet[str]:
    """Return the selected ancestry after checking every alternate chain."""
    if not isinstance(current, str) or not current or current not in parents:
        raise ValueError("missing_current_path")
    if any(not isinstance(key, str) or not key or
           (parent is not None and not isinstance(parent, str))
           for key, parent in parents.items()):
        raise ValueError("invalid_branch")
    selected = set()
    while current is not None:
        if current not in parents or current in selected:
            raise ValueError("invalid_branch")
        selected.add(current)
        current = parents[current]
    visited = selected.copy()
    for node in parents:
        trail = set()
        while node is not None and node not in visited:
            if node not in parents or node in trail:
                raise ValueError("invalid_alternate_branch")
            trail.add(node)
            node = parents[node]
        visited.update(trail)
    return frozenset(selected)


@dataclass(frozen=True)
class EvidenceKey:
    """The complete source identity, co-visible group and literal byte size."""
    source: Hashable
    context: Hashable
    size: int


Batch = Tuple[int, ...]
Plan = Tuple[Batch, ...]


@dataclass(frozen=True)
class Measurements:
    """Exact serialized sizes reported by a caller after checking its limits."""
    content_bytes: int
    characters: int
    delivery_bytes: int


@dataclass(frozen=True)
class BatchPlan:
    batches: Plan
    evidence_before: int
    evidence_after: int
    delivery_before: int
    delivery_after: int


def group_by_source(sources: Sequence[Hashable], *, batch_size: int,
                    measure: Callable[[Plan], Optional[Tuple[int, int, int]]],
                    original: Plan) -> Optional[Plan]:
    """Consider a stable grouping of an already authorized sequence.

    The callback returns the total evidence bytes, total request bytes and
    largest request, or None when a limit fails. Use plan_batches instead
    for inputs with mandatory within-batch context links.
    """
    if (not _natural(batch_size) or not batch_size or not original or not all(original)
            or any(len(b) > batch_size for b in original)
            or any(not _natural(i) for b in original for i in b)
            or sorted(i for b in original for i in b) != list(range(len(sources)))):
        raise ValueError("invalid source grouping")
    groups = defaultdict(list)
    for i, key in enumerate(sources):
        if key is None:
            raise ValueError("missing source identity")
        groups[key].append(i)
    indexes = [i for group in groups.values() for i in group]
    if indexes == list(range(len(sources))):
        return None
    batches = [tuple(sorted(indexes[i:i + batch_size]))
               for i in range(0, len(indexes), batch_size)]
    if len(batches) != len(original):
        return None
    proposal = tuple(sorted(batches, key=lambda b: b[0]))
    if proposal == original:
        return None
    new = measure(proposal)
    prior = measure(original) if new is not None else None
    if prior is None:
        return None
    if not all(len(cost) == 3 and all(map(_natural, cost)) for cost in (new, prior)):
        raise ValueError("invalid source measurements")
    if new[0] < prior[0] and new[1] < prior[1] and new[2] <= prior[2]:
        return proposal
    return None


def _proposals(original, keys):
    # Keep all records that previously shared a context within a batch together.
    blocks = defaultdict(list)
    for part in original:
        together = defaultdict(list)
        for index in part:
            together[keys[index].context].append(index)
        for unit in together.values():
            key = keys[unit[0]].source
            if any(keys[i].source != key for i in unit):
                return
            blocks[key].append(unit)
    if all(len(units) == 1 for units in blocks.values()):
        return
    sizes = {k: keys[units[0][0]].size for k, units in blocks.items()}
    counts = {k: sum(map(len, units)) for k, units in blocks.items()}
    capacities = list(map(len, original))
    seen = {original}
    for order in (list(blocks),
                  sorted(blocks, key=lambda k: -sizes[k]),
                  sorted(blocks, key=lambda k: -counts[k]),
                  sorted(blocks, key=lambda k: (-counts[k], -sizes[k])),
                  sorted(blocks, key=lambda k: (-max(map(len, blocks[k])), -sizes[k]))):
        for largest in (True, False):
            bins = [[] for _ in original]
            for k in order:
                units = blocks[k]
                if largest:
                    units = sorted(units, key=len, reverse=True)
                for unit in units:
                    available = [i for i, items in enumerate(bins)
                                 if len(items) + len(unit) <= capacities[i]]
                    if not available:
                        break

                    def rank(i):
                        same = any(keys[j].source == k for j in bins[i])
                        return not same, bool(bins[i]) and not same, capacities[i] - len(bins[i]), i

                    bins[min(available, key=rank)].extend(unit)
                else:
                    continue
                break
            else:
                plan = tuple(sorted((tuple(sorted(b)) for b in bins), key=lambda b: b[0]))
                if plan not in seen:
                    seen.add(plan)
                    yield plan


def _natural(value):
    return type(value) is int and value >= 0


def plan_batches(batches: Sequence[Sequence[int]], keys: Mapping[int, EvidenceKey], *,
                 weight: Callable[[Batch], Tuple[int, int]],
                 measure: Callable[[Batch], Optional[Measurements]],
                 max_characters: int) -> Optional[BatchPlan]:
    """Try at most ten deterministic layouts with the same capacity multiset.

    Callbacks are pure local measurements. weight returns distinct evidence
    bytes and characters. measure returns None if a packet would be invalid.
    A result must reduce distinct evidence, content and delivered byte totals
    without exceeding any previous single-packet maximum. None keeps the
    original layout. The host retains eligibility, limits and review order.
    """
    original = tuple(tuple(part) for part in batches)
    ids = [i for part in original for i in part]
    if (not original or not all(original) or not _natural(max_characters)
            or any(not _natural(i) for i in ids) or len(ids) != len(set(ids))
            or any(tuple(sorted(part)) != part for part in original)
            or set(ids) != set(keys)):
        raise ValueError("invalid evidence partition")
    identities = {}
    for row in keys.values():
        if (not isinstance(row, EvidenceKey) or row.source is None or row.context is None
                or not _natural(row.size) or identities.setdefault(row.source, row) != row):
            raise ValueError("inconsistent evidence identity")
    weights = {}
    packets = {}

    def cost(batch):
        if batch not in weights:
            size, count = weight(batch)
            if not _natural(size) or not _natural(count):
                raise ValueError("invalid evidence weight")
            weights[batch] = size, count
        return weights[batch]

    def totals(plan):
        values = []
        for batch in plan:
            if batch not in packets:
                packets[batch] = measure(batch)
            m = packets[batch]
            if m is None:
                return None
            if not isinstance(m, Measurements) or not all(map(_natural, (
                    m.content_bytes, m.characters, m.delivery_bytes))):
                raise ValueError("invalid packet sizes")
            values.append(m)
        return (sum(m.content_bytes for m in values), max(m.content_bytes for m in values),
                max(m.characters for m in values), sum(m.delivery_bytes for m in values),
                max(m.delivery_bytes for m in values))

    initial = best = sum(cost(b)[0] for b in original)
    prior = chosen = None
    for plan in _proposals(original, keys):
        if (sorted(map(len, plan)) != sorted(map(len, original))
                or sorted(i for b in plan for i in b) != sorted(ids)):
            raise ValueError("incomplete evidence plan")
        if any(cost(b)[1] > max_characters for b in plan):
            continue
        size = sum(cost(b)[0] for b in plan)
        if size >= best:
            continue
        if prior is None:
            prior = totals(original)
            if prior is None:
                return None
        new = totals(plan)
        if (new and new[0] < prior[0] and new[1] <= prior[1] and new[2] <= prior[2]
                and new[3] < prior[3] and new[4] <= prior[4]):
            best = size
            chosen = BatchPlan(plan, initial, best, prior[3], new[3])
    return chosen
