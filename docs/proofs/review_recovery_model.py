"""Exhaustive finite-state model of reviewed-source commits and interrupted retries.

Run directly with Python 3.9+. No filesystem access or external package is needed.
"""
from collections import deque
from dataclasses import dataclass, replace
from itertools import product
import json


@dataclass(frozen=True)
class Ticket:
    target: int
    actor: int
    force_used: bool
    audit_extra: int


@dataclass(frozen=True)
class State:
    intent: object = None
    sources: tuple = ()  # In commit order; each ticket is ghost provenance.
    decision: object = None  # ("approve", ticket) or ("reject", actor)
    status: str = "pending"
    merged_into: object = None


APPROVALS = [("approve", Ticket(*args))
             for args in product(range(2), range(2), (False, True), range(2))]
REQUESTS = APPROVALS + [("reject", 0), ("reject", 1)]


def writes(start, request, with_intent):
    """Yield complete durable states after each I/O boundary of one request."""
    s = start
    if s.status != "pending":
        return
    action, arg = request
    if s.decision:
        action, arg = s.decision
    elif with_intent and s.intent and s.intent in s.sources:
        action, arg = "approve", s.intent
    if action == "reject":
        if not s.decision:
            s = replace(s, decision=(action, arg))
            yield s
        yield replace(s, intent=None, status="rejected")
        return
    existing = next((item for item in s.sources if item.target == arg.target), None)
    if existing is None:
        if with_intent:
            s = replace(s, intent=arg)
            yield s
        s = replace(s, sources=s.sources + (arg,))
        yield s
    elif not with_intent and not s.decision:
        # Old same-target marker recovery records the retrying actor/metadata
        # and resets the force indication because validation was skipped.
        arg = replace(arg, force_used=False)
    if not s.decision:
        s = replace(s, decision=("approve", arg))
        yield s
    yield replace(s, intent=None, status="approved", merged_into=arg.target)


def violations(s):
    failed = []
    if len(s.sources) > 1:
        failed.append("source materialized more than once")
    if s.decision:
        action, arg = s.decision
        if action == "approve" and s.sources != (arg,):
            failed.append("approved decision does not name exact original ticket")
        if action == "reject" and s.sources:
            failed.append("rejection coexists with materialized source")
    if s.status != "pending" and (
            not s.decision or s.status != {"approve": "approved", "reject": "rejected"}[s.decision[0]]
            or s.merged_into != (s.sources[0].target if s.status == "approved" and s.sources else None)
            or s.intent is not None):
        failed.append("terminal metadata conflicts with decision")
    return failed


def check(with_intent):
    origin = State()
    predecessor = {origin: None}
    queue = deque([origin])
    transitions = terminal_requests = 0
    max_writes = 0
    counterexamples = {}
    while queue:
        s = queue.popleft()
        for cmd in REQUESTS:
            states = list(writes(s, cmd, with_intent))
            max_writes = max(len(states), max_writes)
            if states:
                # After finite interruptions any complete successful retry
                # terminates the decision. A crash before a write is a stutter.
                assert states[-1].status != "pending"
            else:
                terminal_requests += 1
                assert s.status != "pending"
            for step, n in enumerate(states, 1):
                transitions += 1
                label = f"{cmd} interrupted after durable write {step}"
                for problem in violations(n):
                    if problem in counterexamples:
                        continue
                    path, v = [label], s
                    while predecessor[v] is not None:
                        v, edge = predecessor[v]
                        path.append(edge)
                    counterexamples[problem] = list(reversed(path))
                if n not in predecessor and not violations(n):
                    predecessor[n] = (s, label)
                    queue.append(n)
    return {"states_without_violation": len(predecessor), "write_boundary_instances": transitions,
            "terminal_request_instances": terminal_requests, "max_writes_per_request": max_writes,
            "counterexamples": counterexamples}


if __name__ == "__main__":
    old, new = check(False), check(True)
    assert {"source materialized more than once", "approved decision does not name exact original ticket",
            "rejection coexists with materialized source"} <= old["counterexamples"].keys()
    assert not new["counterexamples"]
    print(json.dumps({"reference": old, "prepared": new}, indent=2))
