"""Generated regression families from MemDSL's published contracts and history."""

from itertools import permutations, product
import json

import pytest

from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.query import build_evidence_pack


def cases(*domains, repeat=1):
    return list(product(*domains, repeat=repeat))


def source_workspace(*declarations):
    ws = Workspace()
    ws.add_document(parse_text("\n".join(declarations), file="synthetic.mem"))
    return ws


def declaration(kind, name, *, status="active", claim="synthetic beacon", relation=""):
    return f'''{kind} {name} {{
      lifecycle {{ status: {status} }}
      claim: "{claim}"
      evidence {{ source: fixture quote: "Synthetic fixture." }}
      {relation}
    }}'''


@pytest.mark.parametrize("run", [
    "".join(chars)
    for size in (1, 2, 3)
    for chars in product(("水", "灯", "\U00020000"), repeat=size)
])
def test_han_run_token_boundaries_and_lookup(run):
    """a5fe888. English and Han share a field, each Han term retrieves its source."""
    from memdsl.lexical import query_terms

    terms = [run] if len(run) == 1 else [a + b for a, b in zip(run, run[1:])]
    assert query_terms("the RED" + run + "!blue_2") == ["red", *terms, "blue_2"]
    ws = source_workspace(declaration("fact", "sample", claim="RED" + run + "!blue_2"))
    for term in set(terms) | {"blue_2", "red"}:
        pack = build_evidence_pack(ws, term)
        assert [hit.declaration.id for hit in pack.context] == ["fact:sample"]
    assert not build_evidence_pack(ws, "山川").context


@pytest.mark.parametrize("population,limit", cases((0, 1, 2, 7, 49, 50, 51), (0, 1, 5, 49, 50, 51)))
def test_vocabulary_completeness(population, limit):
    """c13d1e3. Changing the bound preserves the known size and prefix."""
    from memdsl.query import workspace_vocabulary

    ws = source_workspace(*(f"entity Name{i} {{ status: active }}" for i in range(population)))
    vocabulary = workspace_vocabulary(ws, limit=limit)
    listed = [item["symbol"] for item in vocabulary["subjects"]]
    assert listed == [f"Name{i}" for i in range(min(population, limit))]
    assert vocabulary.get("subjects_total", len(listed)) == population
    assert vocabulary.get("subjects_truncated", False) == (population > limit)


@pytest.mark.parametrize("active_count,draft_count,limit", cases(range(3), range(3), (1, 2)))
def test_ranked_lanes_have_independent_limits(active_count, draft_count, limit):
    """72274d9. Adding draft hits changes only the provisional result lane."""
    active = [declaration("fact", f"current{i}") for i in range(active_count)]
    drafts = [declaration("fact", f"draft{i}", claim="beacon beacon", status="candidate")
              for i in range(draft_count)]
    baseline = build_evidence_pack(source_workspace(*active), "beacon", limit=limit).as_dict()
    actual = build_evidence_pack(source_workspace(*active, *drafts), "beacon", limit=limit).as_dict()
    for key in ("must", "should", "context", "conflicts", "missing"):
        assert actual[key] == baseline[key]
    assert len(actual.get("provisional", [])) == min(draft_count, limit)


@pytest.mark.parametrize("kind,status,reverse", cases(
    ("fact", "decision", "preference"), ("active", "candidate"), (False, True),
))
def test_text_evidence_identifies_each_returned_sources_standing(kind, status, reverse):
    """72274d9. Readers of the text pack can recover the authority of each source."""
    feature = declaration(kind, "swatch", status=status)
    control = declaration("fact", "control")
    ws = source_workspace(*(reversed((feature, control)) if reverse else (feature, control)))
    pack = build_evidence_pack(ws, "beacon")
    lines = pack.render_text().splitlines()
    source_id = f"{kind}:swatch"
    row, = (line for line in lines if line.startswith(f"- [{source_id}] "))
    assert f"status={status}" in row
    assert f"runtime_role={ws.by_id(source_id).runtime_role}" in row
    assert f'"status":"{status}"' in row


@pytest.mark.parametrize("branch,reverse", cases(("violations", "exceptions_applied", "unknowns"), (False, True)))
@pytest.mark.parametrize("name", ("swatch", "tile"))
def test_compliance_evidence_retains_the_source_lifecycle_across_outcomes(branch, reverse, name):
    """72274d9. A guard outcome carries the standing of the rule that produced it."""
    from memdsl.compliance import check_compliance

    guard = "" if branch == "unknowns" else 'guard { deny_any: ["indigo"] }'
    record = declaration("boundary", name, relation=f'scope: global force: hard exceptions: ["permit"] {guard}')
    records = (record, declaration("fact", "control"))
    ws = source_workspace(*(reversed(records) if reverse else records))
    result = check_compliance(ws, "prepare swatch", "indigo",
                              exceptions=["permit"] if branch == "exceptions_applied" else []).as_dict()
    expected = ws.by_id(f"boundary:{name}")
    for lane in ("applicable_must", "evaluated", branch):
        row, = result[lane]
        assert row["id"] == expected.id
        assert row.get("lifecycle") == expected.lifecycle
        if lane != "evaluated":
            assert row.get("status") == expected.status


@pytest.mark.parametrize("kind,source_status,target_status", cases(
    ("principle", "preference"), ("active", "candidate", "archived"),
    ("active", "candidate", "retracted"),
))
def test_conflict_requires_two_selected_authoritative_endpoints(kind, source_status, target_status):
    """72274d9. A provisional hit cannot introduce a conflict at either endpoint."""
    guide = declaration(kind, "guide", status=source_status,
                        relation='force: strong relations { conflicts_with: ["fact:sample"] }')
    sample = declaration("fact", "sample", status=target_status)
    for order in ((guide, sample), (sample, guide)):
        pack = build_evidence_pack(source_workspace(*order), "beacon")
        assert [d.id for d in pack.should] == ([f"{kind}:guide"] if source_status == "active" else [])
        assert [hit.declaration.id for hit in pack.context] == (["fact:sample"] if target_status == "active" else [])
        expected = [(f"{kind}:guide", "fact:sample")] if source_status == target_status == "active" else []
        assert [(d.id, other) for d, other in pack.conflicts] == expected


@pytest.mark.parametrize("name,code", cases(
    ("CatalogCursorError", "TraceAnchorError", "TraceCursorError", "ResolvedCursorError"),
    ("unknown", "游标", ""),
))
def test_read_errors_keep_the_public_exception_hierarchy(name, code):
    """Public readers expose four distinct, direct ValueError subclasses."""
    import memdsl

    cls = getattr(memdsl, name)
    assert cls.__mro__ == (cls, ValueError, Exception, BaseException, object)
    for message in ("", "sample", "句柄"):
        error = cls(code, message)
        assert error.code == code
        assert error.args == (f"{code}: {message}",)


@pytest.mark.parametrize("status,alias", cases(
    ("active", "candidate", "archived", "retracted"), ("opal", "river stone", "silver-map"),
))
def test_only_current_symbols_resolve_their_aliases(status, alias):
    """72274d9. Only an active symbol can supply a query's resolved subject."""
    ws = source_workspace(f'entity Subject {{ aliases: ["{alias}"] status: {status} }}')
    pack = build_evidence_pack(ws, alias)
    assert pack.resolved_subjects == (["Subject"] if status == "active" else [])


@pytest.mark.parametrize("population,allowed", cases(range(1, 8), (False, True)))
def test_excluded_matches_are_counted_before_preview(population, allowed):
    """fc40604. Filtering can hide matches but still explains their existence."""
    ws = source_workspace(*(declaration("fact", f"entry{i}") for i in range(population)))
    pack = build_evidence_pack(ws, "beacon", kinds=["fact" if allowed else "decision"])
    trace = pack.as_dict().get("search_trace", {})
    excluded = trace.get("excluded_by_filters_total", 0)
    assert excluded == (0 if allowed else population)
    assert len(trace.get("excluded_by_filters", [])) == min(5, excluded)
    assert bool(pack.context) == allowed
    assert any("excluded by type/subject filters" in s for s in pack.missing) == (not allowed)


@pytest.mark.parametrize("active,drafts,kind,filtered", cases((0, 1, 6), (0, 2), ("fact", "open_issue"), (False, True)))
def test_only_active_matches_explain_filtered_counts_and_open_questions(active, drafts, kind, filtered):
    """72274d9. Candidate records cannot add factual gaps or inflate the filtered active count."""
    records = [declaration(kind, f"record{i}", status="active" if i < active else "candidate")
               for i in range(active + drafts)]
    for ordered in (records, records[::-1]):
        pack = build_evidence_pack(source_workspace(*ordered), "beacon", kinds=["decision"] if filtered else None)
        counts = [int(line.split()[0]) for line in pack.missing if "excluded by type/subject filters" in line]
        assert counts == ([active] if filtered and active else [])
        questions = {f"{kind}:record{i}" for i in range(active) if not filtered and kind == "open_issue"}
        surfaced = {line.split("[", 1)[1].split("]", 1)[0] for line in pack.missing if line.startswith("question [")}
        assert surfaced == questions


def closes_cycle(source, target, targets):
    # Independent reachability oracle. A simple path has at most N edges.
    for _ in targets:
        if target is None:
            return False
        if target == source:
            return True
        target = targets[target]
    return False


@pytest.mark.parametrize("targets", cases((None, 0, 1, 2), repeat=3))
def test_current_graph_ignores_only_cycle_edges_and_reports_every_fork(targets):
    """cf11bf8 / 244e8d2. Exhaust every three-node functional revision graph."""
    from memdsl.linter import lint
    from memdsl.query import build_memory_map

    declarations = []
    cycles, superseded = set(), []
    for source, target in enumerate(targets):
        relation = ""
        if target is not None:
            relation = f"relations {{ supersedes: node{target} }}"
            if closes_cycle(source, target, targets):
                cycles.add(f"fact:node{source}")
            else:
                superseded.append(target)
        declarations.append(declaration("fact", f"node{source}", relation=relation))
    expected_visible = {f"fact:node{i}" for i in range(3) if i not in superseded}
    for order in (declarations, reversed(declarations)):
        ws = source_workspace(*order)
        visible = {item["id"] for module in build_memory_map(ws)["modules"] for item in module["items"]}
        assert visible == expected_visible
        diagnostics = lint(ws)
        assert {d.decl_id for d in diagnostics if d.code == "revision_cycle"} == cycles
        fork_targets = {i for i in superseded if superseded.count(i) > 1}
        expected_forks = {
            f"fact:node{i}" for i, target in enumerate(targets)
            if target in fork_targets and f"fact:node{i}" not in cycles
        }
        assert {
            d.decl_id for d in diagnostics if d.code == "supersedes_fork"
        } == expected_forks


DRAFT_REVISION_CASES = cases(("active", "candidate", "archived", "retracted"),
                             ("earlier", "fact:earlier"), (False, True))


def check_draft_visibility(status, reference, reverse, *, allow_candidate_revision):
    """Check two historical draft contracts using only public Map and Query."""
    from memdsl.query import build_memory_map

    older = declaration("fact", "earlier", status="candidate", claim="Fictional marmalade.")
    newer = declaration("fact", "later", status=status, claim="Fictional citrus.",
                        relation=f'relations {{ supersedes: "{reference}" }}')
    ws = source_workspace(*(reversed((older, newer)) if reverse else (older, newer)))
    old_hidden = status == "active" or (allow_candidate_revision and status == "candidate")
    mapped = {item["id"] for mod in build_memory_map(ws)["modules"] for item in mod["items"]}
    provisional = {hit.declaration.id for hit in build_evidence_pack(ws, "marmalade").provisional}
    assert ("fact:earlier" not in mapped) == old_hidden
    assert ("fact:earlier" not in provisional) == old_hidden


@pytest.mark.parametrize("status,reference,reverse", DRAFT_REVISION_CASES)
def test_draft_revisions_require_active_source_on_main(status, reference, reverse):
    check_draft_visibility(status, reference, reverse, allow_candidate_revision=False)


@pytest.mark.parametrize("copies,target_kind,reference", cases(
    (1, 2, 3), ("fact", "decision"), ("item", "fact:item", "decision:item", "state:item", "absent"),
))
def test_reference_resolution_uses_exact_identity(copies, target_kind, reference):
    """244e8d2 / cf11bf8. Full ids resolve exactly and bare ids only when unique."""
    from memdsl.compiler import compile_workspace

    kinds = ["fact"] + [target_kind] * (copies - 1)
    candidate_ids = [f"{kind}:item" for kind in kinds]
    matches = [item for item in candidate_ids if reference in ("item", item)]
    ws = source_workspace(*(declaration(kind, "item") for kind in kinds),
                          declaration("fact", "referent", relation=f'relations {{ supersedes: "{reference}" }}'))
    compiled = compile_workspace(ws)
    resolution = compiled.resolve_reference(reference)
    assert (resolution.declaration.id if resolution.declaration else None) == (
        matches[0] if len(matches) == 1 else None)
    assert {edge.target_id for edge in compiled.authoritative_supersedes} == (
        set(matches) if len(matches) == 1 else set())
    diagnostics = {d.code for d in compiled.diagnostics}
    if len(matches) > 1 and len(set(matches)) > 1:
        assert "ambiguous_relation_target" in diagnostics
    if not matches and reference.endswith(":item"):
        assert "relation_target_kind_mismatch" in diagnostics


@pytest.mark.parametrize("width,prefix,reverse", cases(range(4), ("state", "boundary"), (False, True)))
def test_wrong_reference_kind_retains_all_diagnostic_candidates(width, prefix, reverse):
    """cf11bf8. A wrong explicit kind can explain alternatives without resolving one."""
    from memdsl.compiler import compile_workspace

    kinds = ["fact", "decision", "fact"][:width]
    if reverse:
        kinds.reverse()
    ws = source_workspace(*(declaration(kind, "swatch") for kind in kinds))
    result = compile_workspace(ws).resolve_reference(f"{prefix}:swatch")
    assert result.status == ("kind_mismatch" if kinds else "not_found")
    assert result.declaration is None
    assert sorted(result.candidate_ids) == sorted(f"{kind}:swatch" for kind in kinds)


@pytest.mark.parametrize("kind,status,reference", cases(
    ("fact", "decision"), ("active", "candidate", "retracted", "archived"),
    ("target", "fact:target", "state:target"),
))
def test_current_set_respects_source_standing(kind, status, reference):
    """244e8d2 (related side branch f75e7e7). Standing and identity both matter."""
    from memdsl.query import build_memory_map, workspace_vocabulary

    target = declaration("fact", "target")
    successor = declaration(kind, "successor", status=status,
                            relation=f'relations {{ supersedes: "{reference}" }}')
    for rows in ((target, successor), (successor, target)):
        ws = source_workspace(*rows)
        memory_map = build_memory_map(ws)
        visible = [item["id"] for module in memory_map["modules"] for item in module["items"]]
        assert ("fact:target" not in visible) == (status == "active" and reference != "state:target")
        assert sum(workspace_vocabulary(ws)["types"].values()) == len(visible)


@pytest.mark.parametrize("successors,reverse", cases((1, 2, 3), (True, False)))
def test_mcp_current_count_agrees_across_surfaces(tmp_path, successors, reverse):
    """244e8d2. A revision fork has the same current set across all v1 counts."""
    from memdsl.mcp_service import MemdslMCPService

    rows = [declaration("fact", "target")]
    rows.extend(declaration("fact", f"next{i}", relation="relations { supersedes: target }")
                for i in range(successors))
    (tmp_path / "nodes.mem").write_text("\n".join(reversed(rows) if reverse else rows), encoding="utf-8")
    service = MemdslMCPService([str(tmp_path)])
    memory_map = service.memory_map()
    assert {
        memory_map["declarations"], memory_map["vocabulary"]["types"]["fact"],
        service.status()["active_declarations"], service.list_declarations()["total"],
    } == {successors}


@pytest.mark.parametrize("standing,reference,reverse", cases(
    ("active", "archived", "candidate", "retracted"),
    ("earlier", "fact:earlier", "state:earlier"), (False, True),
))
def test_mcp_filtered_list_retains_revision_history(tmp_path, standing, reference, reverse):
    """244e8d2. A revision in another type can hide a fact in the current list."""
    from memdsl.mcp_service import MemdslMCPService

    rows = [
        declaration("fact", "earlier"), declaration("fact", "standing"),
        declaration("fact", "older_archive", status="archived"),
        declaration("decision", "change", status=standing,
                    relation=f'relations {{ supersedes: "{reference}" }}'),
    ]
    (tmp_path / "catalog.mem").write_text(
        "\n".join(reversed(rows) if reverse else rows), encoding="utf-8")
    service = MemdslMCPService([str(tmp_path)])
    current = {"fact:standing", "fact:earlier"}
    if standing == "active" and reference != "state:earlier":
        current.remove("fact:earlier")
    history = {"fact:standing", "fact:earlier", "fact:older_archive"}
    for include_inactive, expected in ((False, current), (True, history)):
        filters = {"kind": "fact", "include_inactive": include_inactive}
        full = service.list_declarations(**filters)
        first = service.list_declarations(**filters, limit=1)
        assert {item["id"] for item in full["items"]} == expected
        assert full["total"] == first["total"] == len(expected)
        assert first["items"] == full["items"][:1]


@pytest.mark.parametrize("status,marker", cases(
    ("candidate", "archived", "retracted"), ("cobalt", "umber", "indigo"),
))
def test_drafts_preserve_current_constraint_decisions(status, marker):
    """244e8d2. Query and compliance both keep a current workspace rule."""
    from memdsl.compliance import check_compliance

    rule = f'''boundary palette {{
      rule: "Use the selected fictional palette." scope: global force: hard status: active
      guard {{ deny_any: ["{marker}"] }}
      evidence {{ source: fixture quote: "Fictional palette rule." }}
    }}'''
    revision = declaration("fact", "palette_note", status=status,
                           relation="relations { supersedes: palette }")
    for ws in (source_workspace(rule), source_workspace(rule, revision)):
        assert [r.id for r in build_evidence_pack(ws, "palette").must] == ["boundary:palette"]
        assert check_compliance(ws, "Select a paint sample.", marker).verdict == "block"


@pytest.mark.parametrize("standing,ref,reverse", cases(
    ("active", "candidate", "archived", "retracted"), ("palette", "boundary:palette"), (False, True),
))
def test_flat_benchmark_reports_current_constraint_recall(standing, ref, reverse):
    """244e8d2. The comparison arm must score recall against source standing."""
    from memdsl.benchmark import ComplianceCase, run_compliance_benchmark

    rule = '''boundary palette {
      rule: "Use cobalt." force: hard status: active scope: global
      guard { deny_any: ["scarlet"] } evidence { source: fixture quote: "Fictional sample." }
    }'''
    revision = declaration("fact", "later", status=standing, relation=f'relations {{ supersedes: "{ref}" }}')
    expected = [] if standing == "active" else ["boundary:palette"]
    case = ComplianceCase("paint", "cobalt", "clear", "allow", expected, [], [])
    ws = source_workspace(*(reversed((rule, revision)) if reverse else (rule, revision)))
    arm = run_compliance_benchmark(ws, [case])["modes"]["flat_context"]
    assert arm["cases"][0]["applicable_must"] == expected
    assert arm["metrics"]["constraint_recall"] == 1.0


@pytest.mark.parametrize("copies,order", cases((2, 3, 4), ("normal", "reverse")))
def test_explain_reports_duplicate_occurrences(tmp_path, copies, order):
    """cf11bf8. Single resolution cannot arbitrarily choose one duplicate."""
    from memdsl.mcp_service import MemdslMCPService

    rows = [declaration("fact", "copy", claim=f"Marker {i}") for i in range(copies)]
    (tmp_path / "nodes.mem").write_text(
        "\n".join(rows if order == "normal" else reversed(rows)), encoding="utf-8")
    service = MemdslMCPService([str(tmp_path)])
    assert service.list_declarations()["total"] == copies
    for reference in ("copy", "fact:copy"):
        result = service.explain(reference)
        assert result["status"] == "ambiguous"
        if reference.startswith("fact:"):
            assert result["occurrences"] == copies


@pytest.mark.parametrize("other,reverse,reference", cases(
    ("fact", "decision"), (False, True), ("palette", "fact:palette", "decision:palette", "absent"),
))
def test_text_explain_requires_one_matching_occurrence(other, reverse, reference):
    """cf11bf8. Text explain must select only a unique, correctly typed source."""
    from memdsl.query import explain

    kinds = ["fact", other]
    if reverse:
        kinds.reverse()
    ws = source_workspace(*(declaration(kind, "palette") for kind in kinds))
    matches = [f"{kind}:palette" for kind in kinds if reference in ("palette", f"{kind}:palette")]
    output = explain(ws, reference)
    if len(matches) == 1:
        assert output.splitlines()[0] == matches[0]
    elif matches:
        assert output == f"declaration '{reference}' is ambiguous and cannot be resolved safely"
    else:
        assert output == f"declaration '{reference}' not found"


@pytest.mark.parametrize("relation", [
    "synthetic_" + suffix for suffix in ("supersedes", "related_to", "revision_of")
])
def test_unrecognized_relations_are_reported_without_linking(relation):
    """cf11bf8. Lint reports unknown spellings and normalized relations omit them."""
    from memdsl.linter import lint

    ws = source_workspace(declaration("fact", "target", claim="Synthetic target."), declaration(
        "fact", "source", relation=f"relations {{ {relation}: target }}"))
    assert {d.code for d in lint(ws) if d.decl_id == "fact:source"} == {"unknown_relation"}
    assert not ws.by_id("fact:source").relations()


@pytest.mark.parametrize("length", (1, 2, 3))
def test_decision_sequences_obey_first_committed_decision(tmp_path, length):
    """7ad4126. All short decision retries preserve one source edit and one decision."""
    from memdsl.review import ReviewStore

    for actions in product(("approve", "reject"), repeat=length):
        root = tmp_path / "-".join(actions)
        store = ReviewStore(str(root / ".memdsl"))
        ws = source_workspace()
        pid = store.create(ws, declaration("fact", "sample"))["proposal_id"]
        target = root / "accepted.mem"
        original_decision = actions[0]
        for index, action in enumerate(actions):
            result = (store.approve(pid, ws, str(target)) if action == "approve"
                      else store.reject(pid, reason="reviewed"))
            assert result["ok"] == (index == 0)
        audit = [json.loads(line) for line in (root / ".memdsl" / "audit.log").read_text(encoding="utf-8").splitlines()]
        assert [entry["action"] for entry in audit] == ["propose", original_decision]
        if original_decision == "approve":
            assert target.read_text(encoding="utf-8").count(f"# approved from proposal {pid}") == 1
        else:
            assert not target.exists()


@pytest.mark.parametrize("actions", [("approve", "approve"), ("reject", "reject"),
                                     ("approve", "reject"), ("approve", "reject", "approve")])
def test_concurrent_decisions_have_one_winner(tmp_path, actions):
    """7ad4126. Competing reviews must serialize into a single durable decision."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from memdsl.review import ReviewStore

    ws = source_workspace()
    stage = str(tmp_path / ".memdsl")
    store = ReviewStore(stage)
    pid = store.create(ws, declaration("fact", "sample"))["proposal_id"]
    target = tmp_path / "accepted.mem"
    ready = Barrier(len(actions))
    def worker(action):
        writer = ReviewStore(stage)
        ready.wait(timeout=5)
        return writer.approve(pid, ws, str(target)) if action == "approve" else writer.reject(pid)

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        results = list(pool.map(worker, actions))
    winners = [action for action, result in zip(actions, results) if result["ok"]]
    assert len(winners) == 1
    with open(store.audit_path, encoding="utf-8") as audit:
        assert [json.loads(line)["action"] for line in audit] == ["propose", winners[0]]
    assert target.exists() == (winners[0] == "approve")
    if target.exists():
        assert target.read_text(encoding="utf-8").count(f"# approved from proposal {pid}") == 1


@pytest.mark.parametrize("retries", (1, 2, 3))
def test_approval_recovers_after_interrupted_proposal_write(tmp_path, monkeypatch, retries):
    """7ad4126. The first target and first audit decision survive repeated interruption."""
    from memdsl import review

    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    ws = source_workspace()
    pid = store.create(ws, declaration("fact", "sample"))["proposal_id"]
    target = tmp_path / "accepted.mem"
    with monkeypatch.context() as patch:
        def interrupted(_proposal):
            raise OSError("synthetic interruption")
        patch.setattr(review, "_write_proposal", interrupted)
        for number in range(retries):
            path = target if number == 0 else tmp_path / f"retry{number}.mem"
            with pytest.raises(OSError, match="synthetic interruption"):
                store.approve(pid, ws, str(path))
    retry_target = tmp_path / "retry-final.mem"
    assert store.approve(pid, ws, str(retry_target))["ok"]
    assert set(tmp_path.glob("*.mem")) == {target}
    assert target.read_text(encoding="utf-8").count(f"# approved from proposal {pid}") == 1
    with open(store.audit_path, encoding="utf-8") as handle:
        assert [json.loads(line)["action"] for line in handle] == ["propose", "approve"]


@pytest.mark.parametrize("action,clock_step,retries", cases(("approve", "reject"), (1, 2, 7), (0, 1, 2)))
def test_decision_recovery_uses_the_persisted_time(tmp_path, monkeypatch, action, clock_step, retries):
    """Decision metadata uses the first stored decision, even across interrupted writes."""
    import datetime as dt
    from itertools import count
    from memdsl import review

    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    workspace = source_workspace()
    pid = store.create(workspace, declaration("fact", "sample"))["proposal_id"]
    def decide():
        if action == "approve":
            return store.approve(pid, workspace, str(tmp_path / "accepted.mem"))
        return store.reject(pid, reason="withdrawn")
    ticks = count(0, clock_step)
    epoch = dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(review, "_now_iso", lambda: (epoch + dt.timedelta(seconds=next(ticks))).isoformat())
    with monkeypatch.context() as patch:
        def interrupted(_proposal):
            raise OSError("synthetic interruption")
        patch.setattr(review, "_write_proposal", interrupted)
        for _ in range(retries):
            with pytest.raises(OSError, match="synthetic interruption"):
                decide()
    assert decide()["ok"]
    entries = [r for r in store.audit_entries() if r["action"] == action]
    assert len(entries) == 1
    assert store.get(pid).decided_at == entries[0]["ts"]


@pytest.mark.parametrize("clock_step", (1, 2, 7))
def test_approval_after_interrupted_audit_uses_decision_time(tmp_path, monkeypatch, clock_step):
    from itertools import count
    from memdsl import review

    workspace = source_workspace()
    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    pid = store.create(workspace, declaration("fact", "sample"))["proposal_id"]
    target = tmp_path / "accepted.mem"
    ticks = count(0, clock_step)
    monkeypatch.setattr(review, "_now_iso", lambda: f"2020-01-01T00:00:{next(ticks):02d}+00:00")
    with monkeypatch.context() as patch:
        def interrupt(*_args, **_kwargs):
            raise OSError("synthetic interruption before audit")
        patch.setattr(store, "_audit_once", interrupt)
        with pytest.raises(OSError, match="synthetic interruption"):
            store.approve(pid, workspace, str(target))
    merged = target.read_bytes()
    assert store.approve(pid, workspace, str(target))["ok"]
    assert target.read_bytes() == merged
    decisions = [r for r in store.audit_entries() if r["action"] == "approve"]
    assert len(decisions) == 1
    assert store.get(pid).decided_at == decisions[0]["ts"]


@pytest.mark.parametrize("retry", ["same_target", "another_target", "reject"])
@pytest.mark.parametrize("forced", [False, True])
def test_applied_source_keeps_the_original_review_decision(tmp_path, monkeypatch, retry, forced):
    from memdsl import review

    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    ws = source_workspace()
    source = declaration("fact", "swatch")
    pid = store.create(ws, source)["proposal_id"]
    # A newly occupied ID requires an explicit forced approval at commit time.
    if forced:
        ws.add_document(parse_text(declaration("fact", "swatch", claim="different"), file="existing.mem"))
    target = tmp_path / "accepted.mem"
    other = tmp_path / "other.mem"
    def interrupt(*args, **kwargs):
        raise OSError("interrupted before audit")
    with monkeypatch.context() as patch:
        patch.setattr(store, "_audit_once", interrupt)
        with pytest.raises(OSError, match="interrupted before audit"):
            store.approve(pid, ws, str(target), force=forced, by="first-reviewer",
                          audit_extra={"category": "fixture", "note": ["one\ntwo", "ink\u2028paper"]})
    merged = target.read_bytes()
    reopened = review.ReviewStore(store.staging_dir)
    if retry == "reject":
        result = reopened.reject(pid, by="second-reviewer")
        assert result["status"] == "already_approved"
    else:
        path = target if retry == "same_target" else other
        assert reopened.approve(pid, ws, str(path), force=True, by="second-reviewer")["ok"]
    assert not other.exists() and target.read_bytes() == merged
    events = reopened.audit_entries()
    assert [r["action"] for r in events] == ["propose", "approve"]
    event = events[-1]
    assert (event["into"], event["by"], event["forced"], event["category"]) == (
        str(target), "first-reviewer", forced, "fixture")
    assert event["note"] == ["one\ntwo", "ink\u2028paper"]
    proposal = reopened.get(pid)
    assert (proposal.status, proposal.decided_at, proposal.merged_into) == ("approved", event["ts"], str(target))


@pytest.mark.parametrize("retry", ["approve", "reject"])
def test_recovery_leaves_conflicting_marked_source_for_review(tmp_path, monkeypatch, retry):
    from memdsl import review

    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    ws = source_workspace()
    pid = store.create(ws, declaration("fact", "swatch"))["proposal_id"]
    target = tmp_path / "target.mem"
    with monkeypatch.context() as patch:
        def stop(*args, **kwargs):
            raise OSError("before audit append")
        patch.setattr(store, "_audit_once", stop)
        with pytest.raises(OSError, match="before audit append"):
            store.approve(pid, ws, str(target))
    target.write_text(target.read_text(encoding="utf-8").replace("fact swatch", "fact other"), encoding="utf-8")
    remaining = target.read_bytes()
    other = tmp_path / "another.mem"
    result = store.reject(pid) if retry == "reject" else store.approve(pid, ws, str(other))
    assert result["status"] == "target_marker_mismatch" and store.get(pid).status == "pending"
    assert not other.exists() and target.read_bytes() == remaining
    assert [r["action"] for r in store.audit_entries()] == ["propose"]


@pytest.mark.parametrize("gate", ["target_boundary", "daily_limit"])
def test_automatic_retry_checks_the_original_interrupted_target_and_quota(tmp_path, monkeypatch, gate):
    from memdsl import review

    workspace_root = tmp_path / "workspace"
    workspace_root.mkdir()
    store = review.ReviewStore(str(workspace_root / ".memdsl"))
    ws = source_workspace()
    pid = store.create(ws, declaration("fact", "swatch"))["proposal_id"]
    target = (tmp_path if gate == "target_boundary" else workspace_root) / "original.mem"
    alternate = workspace_root / "alternate.mem"
    with monkeypatch.context() as patch:
        def stop(*args, **kwargs):
            raise OSError("before audit")
        patch.setattr(store, "_audit_once", stop)
        with pytest.raises(OSError, match="before audit"):
            store.approve(pid, ws, str(target), by="first-reviewer")
    if gate == "daily_limit":
        monkeypatch.setattr(store, "_automatic_routes_today", lambda _: 1)
    result = store.approve(pid, ws, str(alternate), workspace_paths=[str(workspace_root)],
                           expected_fingerprint="0" * 64, automatic_daily_limit=0)
    expected = "invalid_auto_merge_target" if gate == "target_boundary" else "daily_limit_reached"
    assert result["status"] == expected and store.get(pid).status == "pending"
    assert [r["action"] for r in store.audit_entries()] == ["propose"] and not alternate.exists()
    assert store.reject(pid)["status"] == "already_approved"
    assert store.audit_entries()[-1]["by"] == "first-reviewer"


@pytest.mark.parametrize("field", ["strict", "self", "details", "release-note"])
@pytest.mark.parametrize("value", [False, "nested\ud800"])
def test_approval_audit_metadata_keys_are_data(tmp_path, field, value):
    from memdsl import review

    ws = source_workspace()
    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    pid = store.create(ws, declaration("fact", "swatch"))["proposal_id"]
    target = tmp_path / "accepted.mem"
    assert store.approve(pid, ws, str(target), audit_extra={field: value})["ok"]
    assert store.audit_entries()[-1][field] == value
    assert store.get(pid).status == "approved" and target.is_file()


@pytest.mark.parametrize("reviewer", ["", None, 17])
def test_invalid_audit_reviewer_leaves_approval_uncommitted(tmp_path, reviewer):
    from memdsl import review

    ws = source_workspace()
    store = review.ReviewStore(str(tmp_path / ".memdsl"))
    pid = store.create(ws, declaration("fact", "swatch"))["proposal_id"]
    target = tmp_path / "accepted.mem"
    with pytest.raises(ValueError):
        store.approve(pid, ws, str(target), by=reviewer)
    assert not target.exists()
    assert store.get(pid).status == "pending"
    assert [r["action"] for r in store.audit_entries()] == ["propose"]
    assert store.reject(pid)["ok"]


@pytest.mark.parametrize("left,right,reverse", cases(
    ("active", "candidate", "archived", "retracted"),
    ("active", "candidate", "archived", "retracted"), (False, True),
))
def test_only_active_query_hits_can_propagate_their_subject_and_scope(left, right, reverse):
    """72274d9. Provisional hits cannot bring unrelated active rules into MUST."""
    rows = []
    expected = {"boundary:global_palette"}
    for name, status in (("ochre", left), ("indigo", right)):
        rows.extend([
            f'entity Painter.{name} {{ canonical_name: "Painter {name}" }}',
            f'fact pigment.{name} {{ claim: "moonquartz" subject: Painter.{name} '
            f'scope: workshop.{name} lifecycle {{ status: {status} }} }}',
            f'boundary subject.{name} {{ rule: "Use a brush" subject: Painter.{name} '
            f'scope: separate.{name} force: hard status: active }}',
            f'boundary scope.{name} {{ rule: "Dry the canvas" scope: workshop.{name} '
            f'force: hard status: active }}',
        ])
        if status == "active":
            expected.update((f"boundary:subject.{name}", f"boundary:scope.{name}"))
    rows.append('boundary global_palette { rule: "Keep a palette" scope: global force: hard status: active }')
    workspace = source_workspace(*(reversed(rows) if reverse else rows))
    pack = build_evidence_pack(workspace, "moonquartz")
    assert {rule.id for rule in pack.must} == expected


@pytest.mark.parametrize("on_disk,changed,marker", cases(
    (False, True), (False, True), ("blue", "灯塔"),
))
def test_catalog_cursor_identity_tracks_the_lexical_contract(tmp_path, monkeypatch, on_disk, changed, marker):
    """a5fe888. A lexical revision invalidates a page token even when source bytes match."""
    from memdsl import compiler
    from memdsl.navigation import build_memory_catalog, CatalogCursorError

    workspace = Workspace()
    for i in range(3):
        file = tmp_path / f"catalog{i}.mem"
        text = f"module fixture.group{i}\n" + declaration("fact", f"item{i}", claim=marker)
        file.write_text(text, encoding="utf8")
        workspace.add_document(parse_text(text, file=str(file)))
    source = [str(tmp_path)] if on_disk else workspace
    monkeypatch.setattr(compiler, "LEXICAL_CONTRACT_VERSION", "fixture.1", raising=False)
    before = compiler.compile_workspace(source)
    token = build_memory_catalog(before, limit=1)["next_cursor"]
    assert token
    monkeypatch.setattr(compiler, "LEXICAL_CONTRACT_VERSION", "fixture.2" if changed else "fixture.1")
    after = compiler.compile_workspace(source)
    if changed:
        with pytest.raises(CatalogCursorError, match="cursor_stale"):
            build_memory_catalog(after, limit=1, cursor=token)
    else:
        assert build_memory_catalog(after, limit=1, cursor=token) == build_memory_catalog(before, limit=1, cursor=token)


SWATCH_TERMS = ("amber", "lilac", "ochre")


@pytest.mark.parametrize("present", (1, 2, 3))
@pytest.mark.parametrize("order", tuple(permutations(SWATCH_TERMS)), ids="-".join)
def test_context_matched_terms_follow_first_query_occurrence(order, present):
    """Each matched term appears once, in query order, in the context JSON."""
    claim_terms = SWATCH_TERMS[:present]
    workspace = source_workspace(declaration("fact", "swatch", claim=" ".join(claim_terms)))
    first, second, third = order
    query = " ".join((first, "absent", first, second, third, second, "absent"))
    context = json.loads(build_evidence_pack(workspace, query).render_json())["context"]
    assert [row["id"] for row in context] == ["fact:swatch"]
    assert context[0]["matched_terms"] == [word for word in order if word in claim_terms]


@pytest.mark.parametrize("order", tuple(permutations(SWATCH_TERMS)), ids="-".join)
@pytest.mark.parametrize("limit", (0, 1, 3))
def test_tied_hits_and_excluded_previews_use_the_same_id_order(order, limit):
    """72274d9. Equal scores rank by declaration ID regardless of input order."""
    workspace = source_workspace(*(declaration("fact", name) for name in order))
    expected = ["fact:" + name for name in sorted(order)]
    active = build_evidence_pack(workspace, "beacon", limit=limit).as_dict()
    assert [item["id"] for item in active["context"]] == expected[:limit]
    filtered = build_evidence_pack(workspace, "beacon", kinds=["decision"], limit=limit).as_dict()
    assert [item["id"] for item in filtered["search_trace"]["excluded_by_filters"]] == expected


@pytest.mark.parametrize("population,limit", cases(range(1, 5), (-4, -2, -1, 0, 1)))
def test_ranking_limit_has_a_zero_lower_bound(population, limit):
    """72274d9. Negative limits cannot return a prefix of the matched sources."""
    workspace = source_workspace(*(declaration("fact", f"item{i}") for i in range(population)))
    pack = build_evidence_pack(workspace, "beacon", limit=limit)
    assert len(pack.context) == min(population, max(0, limit))


@pytest.mark.parametrize("first,second,reverse", cases(("active", "candidate"), ("active", "candidate"), (False, True)))
def test_map_labels_each_serviceable_declaration_with_its_source_lifecycle(first, second, reverse):
    """72274d9. A candidate shown in the memory map must disclose its status."""
    from memdsl.query import build_memory_map, render_memory_map_text

    states = {"fact:ember": first, "fact:lamp": second}
    facts = [declaration("fact", key.split(":")[1], status=value) for key, value in states.items()]
    data = build_memory_map(source_workspace(*(reversed(facts) if reverse else facts)))
    rows = {row["id"]: row for module in data["modules"] for row in module["items"]}
    lines = render_memory_map_text(data).splitlines()
    assert rows.keys() == states.keys()
    for key, status in states.items():
        assert rows[key].get("status") == status
        assert rows[key]["lifecycle"]["status"] == status
        line, = (line for line in lines if line.startswith(f"- [{key}] "))
        assert f"status={status}" in line


@pytest.mark.parametrize("successor,linked,reverse", cases(("active", "candidate"), (False, True), (False, True)))
def test_lint_permits_an_append_only_revision_without_relabeling_history(successor, linked, reverse):
    """244e8d2. A later correction never obliges the author to edit the original record."""
    from memdsl.linter import lint

    original = declaration("fact", "original")
    revision = declaration("fact", "revision", status=successor,
                           relation='supersedes: ["fact:original"]' if linked else "")
    records = (revision, original) if reverse else (original, revision)
    workspace = source_workspace(*records)
    assert not any(diagnostic.code == "unmarked_supersede_status" for diagnostic in lint(workspace))
    assert workspace.by_id("fact:original").status == "active"


@pytest.mark.parametrize("scope,reverse,reference,revision", cases(
    ("global", "pottery"), (False, True), ("old", "boundary:old"),
    ("active_link", "without_link", "marked_and_linked"),
))
def test_query_and_check_agree_on_replaced_boundary(scope, reverse, reference, revision):
    """29ce3ff. Query MUST and compliance both exclude a replaced hard rule."""
    from memdsl.compliance import check_compliance

    old_status = "superseded" if revision == "marked_and_linked" else "active"
    old = f'''boundary old {{
        rule: "Omit purple." force: hard status: {old_status} scope: {scope}
        guard {{ deny_any: ["purple"] }} evidence {{ source: fixture quote: "Old palette." }}
    }}'''
    relation = f'relations {{ supersedes: "{reference}" }}' if revision != "without_link" else ""
    current = f'''boundary current {{
        rule: "Omit ochre." force: hard status: active scope: {scope}
        guard {{ deny_any: ["ochre"] }} evidence {{ source: fixture quote: "New palette." }}
        {relation}
    }}'''
    sample = f'''fact sample {{ claim: "Ceramic glaze." status: active scope: {scope}
        evidence {{ source: fixture quote: "Pottery demonstration." }} }}'''
    ordered_rules = (current, old) if reverse else (old, current)
    ws = source_workspace(sample, *ordered_rules)
    expected = {"boundary:current"}
    if revision == "without_link":
        expected.add("boundary:old")

    query = build_evidence_pack(ws, "glaze")
    check = check_compliance(ws, "glaze", "purple", scope=scope)
    assert {rule.id for rule in check.applicable_must} == expected
    assert check.verdict == ("block" if revision == "without_link" else "allow")
    assert {rule.id for rule in query.must} == expected


@pytest.mark.parametrize("drafts,active_subject,filtered,reverse", cases(
    (0, 1, 2), ("absent", "collection", "exhibit"), (False, True), (False, True),
))
def test_draft_hit_cannot_fill_active_query_or_subject_gap(drafts, active_subject, filtered, reverse):
    """72274d9. A matching draft leaves both active MISSING diagnostics intact."""
    rows = [
        f'''fact draft{i} {{ subject: collection claim: "Ceramic glaze." status: candidate
            evidence {{ source: fixture quote: "Fictional sample." }} }}'''
        for i in range(drafts)
    ]
    if active_subject != "absent":
        rows.append(f'''fact approved {{ subject: {active_subject} claim: "Ceramic glaze."
            status: active evidence {{ source: fixture quote: "Fictional sample." }} }}''')
    ws = source_workspace(*(reversed(rows) if reverse else rows))
    result = build_evidence_pack(ws, "glaze", subject="collection" if filtered else None)
    has_hit = active_subject != "absent" and (not filtered or active_subject == "collection")
    query_missing = any("matched query terms" in line for line in result.missing)
    subject_missing = any("found for subject" in line for line in result.missing)
    assert (query_missing, subject_missing) == (not has_hit, filtered and not has_hit)
