"""Public v3 compilation compared with a model of independent Edge histories."""

from copy import deepcopy
from itertools import permutations, product

from memdsl.compiler import compile_workspace
from memdsl.model import Workspace
from memdsl.parser import parse_text


STATUS = {"confirm": "active", "dispute": "disputed", "retract": "retracted", "supersede": "superseded"}
EDGES = ("cobalt", "rose")


def _workspace(initial):
    workspace = Workspace(schema_version="memdsl.workspace.v3", explicit_edges_enabled=True)
    workspace.add_document(parse_text('''
entity painter { canonical_name: "Fictional painter" }
goal sketch { claim: "Draw a square." }
goal exhibit { claim: "Show the square." }
''', file="nodes.mem"))
    for name, status in initial.items():
        workspace.add_document(parse_text(f'''
relation_edge {name} {{
  declared_by: "entity:painter"
  source: "goal:sketch"
  target: "goal:exhibit"
  relation: supports
  lifecycle {{ status: {status} }}
  evidence {{ source: fiction quote: "Fictional support." }}
}}''', file=name + ".edges.mem"))
    return workspace


def _event(index, edge, action, timestamp):
    replacement = 'replacement: "relation_edge:replacement"' if action == "supersede" else ""
    return parse_text(f'''
relation_edge_event step{index} {{
  edge: "relation_edge:{edge}"
  action: {action}
  event_at: "{timestamp}"
  {replacement}
  lifecycle {{ status: active }}
  evidence {{ source: fiction quote: "Fictional step {index}." }}
}}''', file=f"step{index}.edges.mem")


def test_compiled_edge_lifecycles_match_independent_histories():
    actions = tuple(product(EDGES, STATUS))
    for first, second in (("active", "candidate"), ("candidate", "active")):
        initial = dict(zip(EDGES, (first, second)), replacement="active")
        for length in range(4):
            for schedule in product(actions, repeat=length):
                expected = {name: [] for name in initial}
                events = []
                for index, (name, action) in enumerate(schedule):
                    timestamp = f"2030-04-01T12:00:0{index}Z"
                    events.append(_event(index, name, action, timestamp))
                    expected[name].append((f"relation_edge_event:step{index}", action, timestamp))
                for ordering in (events, list(reversed(events))):
                    workspace = _workspace(initial)
                    original_nodes = [deepcopy(node.fields) for node in workspace.declarations]
                    for document in ordering:
                        workspace.add_document(document)
                    compiled = compile_workspace(workspace)
                    active_ids = set()
                    for name, history in expected.items():
                        edge = compiled.explicit_edges_by_id["relation_edge:" + name]
                        status = STATUS[history[-1][1]] if history else initial[name]
                        assert edge.status == "resolved"
                        assert edge.lifecycle_status == edge.lifecycle["status"] == status
                        assert edge.authoritative == (status == "active")
                        assert [(e.event_id, e.action, e.event_at) for e in edge.events] == history
                        if history:
                            assert edge.lifecycle["last_event"] == history[-1][0]
                            assert edge.lifecycle["last_event_at"] == history[-1][2]
                        if status == "superseded":
                            assert edge.lifecycle["superseded_by"] == "relation_edge:replacement"
                        if status == "active":
                            active_ids.add(edge.edge_id)
                    assert {e.edge_id for e in compiled.authoritative_explicit_edges} == active_ids
                    assert {e.edge_id for e in compiled.explicit_outgoing["goal:sketch"]} == active_ids
                    assert {e.edge_id for e in compiled.explicit_incoming["goal:exhibit"]} == active_ids
                    assert [node.fields for node in workspace.declarations] == original_nodes


def _compile_history(records, insertion_order):
    workspace = _workspace({"cobalt": "candidate"})
    for index in insertion_order:
        action, timestamp = records[index]
        workspace.add_document(_event(index, "cobalt", action, timestamp))
    compiled = compile_workspace(workspace)
    return compiled.explicit_edges_by_id["relation_edge:cobalt"]


def test_offset_aware_events_follow_instants_then_stable_ids():
    records = [
        ("dispute", "2030-04-02T00:00:00+08:00"),  # 16:00Z, tie broken by ID
        ("confirm", "2030-04-01T16:00:00Z"),
        ("retract", "2030-04-01T11:00:00-07:00"),  # 18:00Z
    ]
    for order in permutations(range(3)):
        edge = _compile_history(records, order)
        assert [(e.action, e.event_at) for e in edge.events] == records
        assert edge.lifecycle_status == "retracted"
        assert not edge.authoritative


def test_unspecified_offsets_preserve_text_order_slots_and_invalid_times_are_inert():
    records = [
        ("dispute", "2030-04-02T00:00:00+08:00"),  # 16:00Z
        ("confirm", "2030-04-01T17:00:00"),         # no declared zone
        ("retract", "2030-04-01T11:00:00-07:00"),  # 18:00Z
        ("confirm", "not-a-timestamp"),
    ]
    for order in permutations(range(4)):
        edge = _compile_history(records, order)
        assert [(e.action, e.event_at) for e in edge.events] == records[:3]
        assert edge.lifecycle_status == "retracted"


def test_zone_less_history_retains_legacy_textual_order():
    records = [
        ("dispute", "2030-04-01 19:00:00"),
        ("retract", "2030-04-01T17:00:00"),
    ]
    for order in permutations(range(2)):
        edge = _compile_history(records, order)
        assert [(e.action, e.event_at) for e in edge.events] == records
        assert edge.lifecycle_status == "retracted"
