"""Synthetic manual-review snapshot and current correction checks."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from memdsl import cli, review
from memdsl.model import Workspace
from memdsl.policy import ProposalContext, declaration_content_hash
from memdsl.review import ReviewStore
from memdsl.review_reporting import record_post_review, review_digest
from memdsl.view import resolve_view
from test_review import auto_policy, auto_proposal, policy_workspace


def _fact(name, color, relations=""):
    return f'''fact {name} {{
        claim: "The route is {color}."
        status: active
        relations {{ {relations} }}
        evidence {{ source: synthetic quote: "Use {color}." }}
    }}'''


@pytest.mark.parametrize("same_id", [False, True])
@pytest.mark.parametrize("single_file", [False, True])
def test_two_cli_reviewers_cannot_commit_the_same_snapshot(
    tmp_path, monkeypatch, capsys, same_id, single_file,
):
    source = tmp_path / "seed.mem"
    source.write_text(_fact("old", "blue"), encoding="utf-8")
    path = str(source if single_file else tmp_path)
    store = ReviewStore(str(tmp_path / ".memdsl"))
    ids = [store.submit([path], _fact(
        "new" if same_id else color, color, "supersedes: old"))["proposal_id"]
           for color in ("green", "yellow")]

    ready = Barrier(2)
    load = cli._load

    def reviewed(paths):
        workspace = load(paths)
        ready.wait(timeout=10)
        return workspace

    monkeypatch.setattr(cli, "_load", reviewed)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda pid: cli.main(["review", "approve", path, pid]), ids))
    assert sorted(results) == [0, 1]
    assert "workspace_changed" in capsys.readouterr().err
    assert store.get(ids[results.index(1)]).status == "pending"
    assert [e["action"] for e in store.audit_entries()].count("approve") == 1
    assert (tmp_path / "approved.mem").read_text(encoding="utf-8").count("# approved from") == 1
    assert len(resolve_view(Workspace.load([str(tmp_path)])).authoritative) == 1


@pytest.mark.parametrize("change", ["workspace", "schema", "manifest", "proposal", "target", "into"])
def test_show_fingerprint_binds_the_proposal_inputs_and_chosen_destination(
    policy_workspace, tmp_path, capsys, change,
):
    path = str(policy_workspace)
    store = ReviewStore(str(policy_workspace / ".memdsl"))
    source = policy_workspace / "seed.mem"
    source.write_text(_fact("old", "blue"), encoding="utf-8")
    pid = store.submit([path], auto_proposal())["proposal_id"]
    target = tmp_path / "elsewhere.mem"
    assert cli.main(["review", "show", path, pid, "--into", str(target), "--json"]) == 0
    fingerprint = json.loads(capsys.readouterr().out)["review_fingerprint"]
    if change == "into":
        target = tmp_path / "another.mem"
    elif change == "target":
        target.write_text(_fact("extra", "pink"), encoding="utf-8")
    else:
        changed = {
            "workspace": source,
            "schema": policy_workspace / "demo.memschema.json",
            "manifest": policy_workspace / "memdsl.json",
            "proposal": Path(store.get(pid).path),
        }[change]
        text = changed.read_text(encoding="utf-8")
        if change == "proposal":
            text = text.replace("A verified", "A modified")
        elif change == "workspace":
            text = text.replace("blue", "pink")
        else:
            text += "\n"
        changed.write_text(text, encoding="utf-8")

    before = target.read_bytes() if target.exists() else None
    assert cli.main(["review", "approve", path, pid, "--into", str(target),
                     "--expected-fingerprint", fingerprint, "--force"]) == 1
    assert "workspace_changed" in capsys.readouterr().err
    assert store.get(pid).status == "pending"
    assert (target.read_bytes() if target.exists() else None) == before
    assert [e["action"] for e in store.audit_entries()] == ["propose", "route"]


@pytest.mark.parametrize("interrupt", ["before_audit", "after_audit"])
def test_recovery_finishes_the_original_target_despite_a_changed_snapshot(
    tmp_path, monkeypatch, capsys, interrupt,
):
    path = str(tmp_path)
    store = ReviewStore(str(tmp_path / ".memdsl"))
    pid = store.submit([path], _fact("new", "green"))["proposal_id"]
    assert cli.main(["review", "show", path, pid, "--json"]) == 0
    token = json.loads(capsys.readouterr().out)["review_fingerprint"]
    approve = ["review", "approve", path, pid, "--expected-fingerprint", token]

    def stop(*args, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        if interrupt == "before_audit":
            patch.setattr(ReviewStore, "_audit_once", stop)
        else:
            patch.setattr(review, "_write_proposal", stop)
        assert cli.main(approve) == 1
    target = tmp_path / "approved.mem"
    original = target.read_bytes()
    alternate = tmp_path / "other.mem"
    assert cli.main([*approve, "--into", str(alternate)]) == 0
    assert target.read_bytes() == original and not alternate.exists()
    assert cli.main(approve) == 1
    events = store.audit_entries()
    assert [e["action"] for e in events] == ["propose", "route", "approve"]
    assert events[-1]["review_fingerprint"] == token


def test_legacy_api_validates_the_current_destination_when_not_in_the_inputs(tmp_path):
    store = ReviewStore(str(tmp_path / ".memdsl"))
    ws = Workspace.load([str(tmp_path)])
    proposals = [store.create(ws, _fact("same", color))["proposal_id"] for color in ("pink", "blue")]
    target = str(tmp_path / "approved.mem")
    assert store.approve(proposals[0], ws, target)["ok"]
    result = store.approve(proposals[1], ws, target)
    assert result["status"] == "stale_or_invalid"
    assert "duplicate_declaration_id" in {e["code"] for e in result["errors"]}
    assert store.get(proposals[1]).status == "pending"


@pytest.fixture
def flagged(policy_workspace):
    root = policy_workspace
    store = ReviewStore(str(root / ".memdsl"))
    original = store.submit(
        [str(root)], auto_proposal(), policy=auto_policy(),
        context=ProposalContext(client_id="pytest-host"), write_auto_granted=True)
    assert original["status"] == "auto_approved"
    assert record_post_review(store, original["proposal_id"], verdict="flag")["ok"]
    return root, store


def _correct(flagged, name, targets, *, status="active", relation="supersedes"):
    root, store = flagged
    proposal = store.submit([str(root)], auto_proposal(
        name, relations=f"{relation}: [{targets}]", status=status))
    pid = proposal["proposal_id"]
    assert cli.main(["review", "approve", str(root), pid]) == 0
    return pid


def _digest(flagged):
    root, store = flagged
    view = resolve_view(Workspace.load([str(root)]))
    return review_digest(store.audit_entries(), view=view)


@pytest.mark.parametrize("target", ["candidate.one", '"demo.note:candidate.one"'])
@pytest.mark.parametrize("status", ["candidate", "active"])
def test_digest_separates_approved_from_effective_and_cli_checks_the_view(
    flagged, capsys, target, status,
):
    root, store = flagged
    correction = _correct(flagged, "candidate.two", target, status=status)
    history = review_digest(store.audit_entries())
    assert history["latest_flags"][0]["revision_approved"] is True
    assert history["latest_flags"][0]["superseding_proposal_ids"] == [correction]
    assert history["latest_flags"][0]["revision_resolved"] is None
    assert history["revision_needed"] and history["attention"][0]["priority"] == 1
    capsys.readouterr()
    assert cli.main(["review", "digest", str(root), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["revision_view_id"]
    flag = report["latest_flags"][0]
    assert flag["revision_approved"] is True
    assert flag["superseding_proposal_ids"] == [correction]
    assert flag["revision_resolved"] is (status == "active")
    assert flag["effective_superseding_proposal_ids"] == ([correction] if status == "active" else [])
    assert bool(report["revision_needed"]) is (status != "active")


@pytest.mark.parametrize("change", ["ambiguous", "edited", "missing", "unapproved_successor"])
def test_digest_does_not_clear_a_flag_for_an_unverified_chain(flagged, change):
    root, _ = flagged
    _correct(flagged, "candidate.two", "candidate.one")
    assert not _digest(flagged)["revision_needed"]
    target = root / "approved.mem"
    if change == "edited":
        target.write_text(target.read_text(encoding="utf-8").replace("A verified", "A modified"), encoding="utf-8")
    elif change == "missing":
        target.unlink()
    else:
        source = (_fact("candidate.one", "pink") if change == "ambiguous" else
                  auto_proposal("candidate.three", relations="supersedes: candidate.two", status="active"))
        (root / "direct.mem").write_text(source, encoding="utf-8")
    flag = _digest(flagged)["revision_needed"][0]
    assert flag["revision_approved"] is True
    assert flag["revision_resolved"] is False


def test_correction_approved_without_route_snapshot_still_has_a_decision_binding(flagged):
    root, store = flagged
    ws = Workspace.load([str(root)])
    pid = store.create(ws, auto_proposal(
        "candidate.two", relations="supersedes: candidate.one", status="active"))["proposal_id"]
    assert store.approve(pid, ws, str(root / "approved.mem"))["ok"]
    assert _digest(flagged)["latest_flags"][0]["revision_resolved"] is True


def test_digest_keeps_a_fork_open_until_an_approved_merge(flagged):
    first = _correct(flagged, "candidate.two", "candidate.one")
    second = _correct(flagged, "candidate.three", "candidate.one")
    assert _digest(flagged)["revision_needed"][0]["revision_resolved"] is False
    _correct(flagged, "candidate.settled", "candidate.two, candidate.three")
    report = _digest(flagged)
    assert not report["revision_needed"]
    assert report["latest_flags"][0]["effective_superseding_proposal_ids"] == sorted([first, second])


def test_digest_never_treats_revision_of_alone_as_a_replacement(flagged):
    _correct(flagged, "candidate.two", "candidate.one", relation="revision_of")
    flag = _digest(flagged)["revision_needed"][0]
    assert flag["revision_approved"] is False
    assert flag["revision_resolved"] is False


def test_unreadable_sources_preserve_audit_and_attention(flagged, capsys):
    root, _ = flagged
    _correct(flagged, "candidate.two", '"demo.note:candidate.one"')
    (root / "broken.mem").write_text("fact incomplete {", encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["review", "digest", str(root), "--json"]) == 0
    output = capsys.readouterr()
    assert "cannot verify revisions" in output.err
    flag = json.loads(output.out)["revision_needed"][0]
    assert flag["revision_approved"] is True and flag["revision_resolved"] is None


@pytest.mark.parametrize("automatic", [False, True])
def test_module_inheritance_binds_both_approved_sources_and_preserves_review_gate(
    policy_workspace, automatic,
):
    root = policy_workspace
    paths = [str(root)]
    store = ReviewStore(str(root / ".memdsl"))
    target = root / "approved.mem"
    target.write_text("module synthetic.hall\n", encoding="utf-8")
    options = dict(policy=auto_policy(auto_merge_into=target.name),
                   context=ProposalContext(client_id="pytest-host"),
                   write_auto_granted=True) if automatic else {}
    original = store.submit(paths, auto_proposal(), **options)
    pid = original["proposal_id"]
    if not automatic:
        assert store.approve(pid, Workspace.load(paths), str(target))["ok"]
    verdict = record_post_review(store, pid, verdict="flag")
    assert verdict["status"] == ("post_review_recorded" if automatic else "not_auto_approved")
    correction = _correct((root, store), "candidate.two", "candidate.one")
    before = target.read_bytes()
    entries = store.audit_entries()
    if not automatic:
        # Isolate digest replay without granting human decisions post-review
        # eligibility or inserting a fabricated event in the real audit file.
        entries.append({"action": "post_review", "ts": entries[-1]["ts"],
                        "proposal_id": pid, "verdict": "flag"})
    view = resolve_view(Workspace.load(paths))
    decisions = [e for e in entries if e["action"] == "approve"]
    assert len(decisions) == 2
    for decision in decisions:
        approved = decision["approved_source"]
        assert approved["content_hash"] != approved["proposal_hash"]
        assert approved["content_hash"] == declaration_content_hash(
            view.compiled.resolved_by_id[decision["declaration"]])
    flag = review_digest(entries, view=view)["latest_flags"][0]
    assert flag["revision_resolved"] is True
    assert flag["effective_superseding_proposal_ids"] == [correction]
    assert store.submit(paths, auto_proposal())["status"] == "no_op"
    assert target.read_bytes() == before
    target.write_bytes(before.replace(b"module synthetic.hall", b"module synthetic.wing"))
    moved = resolve_view(Workspace.load(paths))
    assert review_digest(entries, view=moved)["revision_needed"]
    target.write_bytes(before)

    # With only the pre-merge hash, a mismatch cannot be distinguished from
    # a later module move. Old decisions must stay open in this case.
    for decision in decisions:
        approved = decision["approved_source"]
        approved["content_hash"] = approved.pop("proposal_hash")
    assert review_digest(entries, view=view)["revision_needed"]
    for decision in decisions:
        decision.pop("approved_source")
    assert review_digest(entries, view=view)["revision_needed"]


def test_legacy_hash_fallback_requires_exact_visible_content(flagged):
    root, store = flagged
    _correct(flagged, "candidate.two", "candidate.one")
    entries = store.audit_entries()
    for event in entries:
        if event["action"] == "approve":
            event.pop("approved_source")

    def resolved():
        view = resolve_view(Workspace.load([str(root)]))
        return review_digest(entries, view=view)["latest_flags"][0]["revision_resolved"]

    assert resolved()
    target = root / "approved.mem"
    original = target.read_text(encoding="utf-8")
    target.write_text("module moved\n" + original, encoding="utf-8")
    assert not resolved()
    target.write_text(original.replace("demo.note candidate.two", "fact candidate.two"), encoding="utf-8")
    assert not resolved()


@pytest.mark.parametrize("interrupt", ["before_audit", "after_audit"])
@pytest.mark.parametrize("change", ["none", "module", "kind", "body"])
def test_module_bound_recovery_does_not_accept_a_moved_or_changed_declaration(
    tmp_path, monkeypatch, interrupt, change,
):
    target = tmp_path / "approved.mem"
    target.write_text("module synthetic.hall\n", encoding="utf-8")
    store = ReviewStore(str(tmp_path / ".memdsl"))
    ws = Workspace.load([str(tmp_path)])
    pid = store.create(ws, _fact("old", "pink"))["proposal_id"]

    def stop(*args, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        if interrupt == "before_audit":
            patch.setattr(ReviewStore, "_audit_once", stop)
        else:
            patch.setattr(review, "_write_proposal", stop)
        with pytest.raises(OSError, match="synthetic interruption"):
            store.approve(pid, ws, str(target))
    if change != "none":
        old, new = {"module": ("synthetic.hall", "synthetic.wing"),
                    "kind": ("fact old", "preference old"), "body": ("pink", "blue")}[change]
        target.write_text(target.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    before = target.read_bytes()
    result = store.approve(pid, Workspace.load([str(tmp_path)]), str(target))
    if change != "none":
        assert result["status"] == "target_marker_mismatch"
        assert store.get(pid).status == "pending"
    else:
        assert result["ok"] and result["recovered"]
        assert [e["action"] for e in store.audit_entries()] == ["propose", "approve"]
    assert target.read_bytes() == before


@pytest.mark.parametrize("module", ["synthetic.hall", "synthetic.wing"])
@pytest.mark.parametrize("force", [False, True])
def test_no_approval_can_append_a_second_module(tmp_path, module, force):
    (tmp_path / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [],
        "linking": {"visibility": "report"}, "enforcement": {"mode": "quarantine"},
    }), encoding="utf-8")
    target = tmp_path / "approved.mem"
    target.write_text("module synthetic.hall\n" + _fact("old", "pink"), encoding="utf-8")
    store = ReviewStore(str(tmp_path / ".memdsl"))
    paths = [str(tmp_path)]
    pid = store.submit(paths, f"module {module}\n" + _fact("new", "blue"))["proposal_id"]
    before = target.read_bytes()
    result = store.approve(pid, Workspace.load(paths), str(target), force=force)
    assert result["status"] == "target_module_conflict"
    assert target.read_bytes() == before
    assert store.get(pid).status == "pending"
    assert [e["action"] for e in store.audit_entries()] == ["propose", "route"]
    assert not resolve_view(Workspace.load(paths)).quarantined
    # A new file can still declare its first module.
    assert store.approve(pid, Workspace.load(paths), str(tmp_path / "new.mem"))["ok"]
