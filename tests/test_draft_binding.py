"""Synthetic checks for draft provenance at the normal approval gate."""

from pathlib import Path

import pytest

from memdsl import cli, review as review_module
from memdsl.draft_review import stage_draft
from memdsl.drafts import DraftStore
from memdsl.model import Workspace
from memdsl.policy import declaration_content_hash
from memdsl.review import ReviewStore, review_fingerprint, workspace_fingerprint
from memdsl.view import resolve_view


def fact(key, extra="", claim="sample"):
    return (f'fact {key} {{ claim: "{claim}" {extra} '
            'evidence { source: fiction quote: "sample" } }\n')


@pytest.fixture
def garden(tmp_path):
    root = tmp_path / "garden"
    root.mkdir()
    (root / "seed.mem").write_text(fact("seed"), encoding="utf-8")
    paths = [str(root)]
    review = ReviewStore(str(root / ".memdsl"))
    store = DraftStore(tmp_path / "private.db")
    first = store.start("A", workspace_fingerprint(paths))

    def stage(name, changes):
        if name != "A":
            store.fork(name, first)
        version = store.commit(name, first, changes, actor=name, message="observe")
        return stage_draft(store, version, paths, review)["submissions"]

    return paths, review, store, stage


def approve(paths, review, pid, into=None, **kwargs):
    target = str(into or Path(paths[0]) / "approved.mem")
    return review.approve(
        pid, Workspace.load(paths), target, workspace_paths=paths,
        expected_review_fingerprint=review_fingerprint(paths, review.get(pid), target),
        **kwargs)


def test_refreshing_the_fingerprint_cannot_fork_a_retired_target(garden):
    paths, review, _, stage = garden
    jobs = [stage(name, {"bed": fact(name, "supersedes: seed")})["bed"]["proposal_id"]
            for name in "ABC"]
    assert approve(paths, review, jobs[0])["ok"]
    for pid, force in zip(jobs[1:], (False, True)):
        result = approve(paths, review, pid, force=force)
        assert result["status"] == "draft_blocked"
        assert "inactive_target" in result["blockers"]
        assert review.get(pid).status == "pending"
    assert [d.id for d in resolve_view(Workspace.load(paths)).authoritative] == ["fact:A"]
    assert [e["action"] for e in review.audit_entries()].count("approve") == 1


def test_independent_slots_recheck_and_retries_preserve_the_binding(garden):
    paths, review, store, stage = garden
    jobs = stage("A", {"x": fact("rose"), "y": fact("lily")})
    again = stage_draft(store, store.head("A"), paths, review)["submissions"]
    assert all(again[k]["status"] == "no_op" and
               again[k]["proposal_id"] == jobs[k]["proposal_id"] for k in jobs)
    for result in jobs.values():
        assert approve(paths, review, result["proposal_id"])["ok"]


def test_staging_does_not_adopt_an_unbound_pending_duplicate(garden):
    paths, review, _, stage = garden
    existing = review.submit(paths, fact("rose"), client="draft_review")
    with pytest.raises(ValueError, match="binding"):
        stage("A", {"bed": fact("rose")})
    assert approve(paths, review, existing["proposal_id"])["ok"]


def test_pending_duplicate_cannot_drop_or_replace_a_binding(garden):
    paths, review, _, stage = garden
    source = fact("rose")
    pid = stage("A", {"bed": source})["bed"]["proposal_id"]
    duplicate = review.submit(paths, source)
    assert duplicate["status"] == "no_op" and duplicate["proposal_id"] == pid
    with pytest.raises(ValueError, match="binding"):
        stage("B", {"bed": source})
    assert not review.approve(
        pid, Workspace.load(paths), str(Path(paths[0]) / "approved.mem"))["ok"]
    assert approve(paths, review, pid)["ok"]


def test_cli_force_still_rechecks_premises(garden, capsys):
    paths, review, _, stage = garden
    first = stage("A", {"bed": fact("rose", "supersedes: seed")})["bed"]["proposal_id"]
    second = stage("B", {"bed": fact("lily", "depends_on: seed")})["bed"]["proposal_id"]
    assert cli.main(["review", "approve", paths[0], first]) == 0
    assert cli.main(["review", "approve", paths[0], second, "--force"]) == 1
    output = capsys.readouterr()
    assert "draft_blocked" in output.err and "inactive_dependency" in output.err
    assert review.get(second).status == "pending"


def test_interrupted_staging_never_becomes_an_unbound_proposal(garden, monkeypatch):
    paths, review, _, stage = garden

    def stop(*args, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(ReviewStore, "_audit_once", stop)
        with pytest.raises(OSError):
            stage("A", {"bed": fact("rose")})
    pid = review.list()[0].id
    with pytest.raises(review_module.AuditLogError, match="binding"):
        approve(paths, review, pid)
    assert not (Path(paths[0]) / "approved.mem").exists()


def test_draft_requires_reviewed_source_workspace_and_target(garden, tmp_path):
    paths, review, store, stage = garden
    pid = stage("A", {"bed": fact("rose")})["bed"]["proposal_id"]
    target = str(Path(paths[0]) / "approved.mem")
    proposal = review.get(pid)
    file = Path(proposal.path)
    # Display fields cannot confer or remove draft protections.
    source = file.read_text(encoding="utf8").replace("draft_review", "anonymous")
    source = source.replace(proposal.reason, "unrelated")
    file.write_text(source, encoding="utf8")
    row = review.audit_entries()[0]["draft_binding"]
    assert row["head"] == store.head("A") and str(tmp_path) not in str(row)
    assert not review.approve(pid, Workspace.load(paths), target)["ok"]
    assert not review.approve(pid, Workspace.load(paths), target, workspace_paths=paths,
                              expected_fingerprint=workspace_fingerprint(paths))["ok"]
    other = tmp_path / "other"
    other.mkdir()
    (other / "seed.mem").write_text(fact("seed"), encoding="utf8")
    assert workspace_fingerprint([str(other)]) == workspace_fingerprint(paths)
    assert not approve([str(other)], review, pid)["ok"]
    outside = tmp_path / "outside.mem"
    assert not approve(paths, review, pid, into=outside)["ok"]
    assert not outside.exists()
    file.write_text(source.replace("fact rose", "fact changed"), encoding="utf8")
    assert not approve(paths, review, pid, force=True)["ok"]
    assert not Path(target).exists()
    assert review.get(pid).status == "pending"


def test_changed_premise_with_same_id_requires_new_review(garden):
    paths, review, _, stage = garden
    pid = stage("A", {"bed": fact("rose", "depends_on: seed")})["bed"]["proposal_id"]
    (Path(paths[0]) / "seed.mem").write_text(fact("seed", claim="changed"), encoding="utf8")
    assert not approve(paths, review, pid)["ok"]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\r\n", "\n"])
def test_file_newlines_and_unicode_preserve_reviewed_content(garden, separator):
    paths, review, _, stage = garden
    source = fact("rose", claim="new" + separator + "note")
    job = stage("A", {"bed": source})["bed"]
    pid = job["proposal_id"]
    assert approve(paths, review, pid)["ok"]
    accepted = Workspace.load(paths).by_id("fact:rose")
    assert accepted.claim_text == "new" + ("\n" if separator == "\r\n" else separator) + "note"
    assert job["content_hash"] == declaration_content_hash(accepted)
    assert job["content_hash"] == review.audit_entries()[-1]["approved_source"]["content_hash"]


@pytest.mark.parametrize("interruption", ["before_audit", "after_audit"])
def test_recovery_finishes_exactly_one_bound_approval(garden, monkeypatch, interruption):
    paths, review, _, stage = garden
    pid = stage("A", {"bed": fact("rose", "supersedes: seed")})["bed"]["proposal_id"]

    def interrupt(*args, **kwargs):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        if interruption == "before_audit":
            patch.setattr(ReviewStore, "_audit_once", interrupt)
        else:
            patch.setattr(review_module, "_write_proposal", interrupt)
        with pytest.raises(OSError):
            approve(paths, review, pid)
    result = approve(paths, review, pid)
    assert result["ok"] and result["recovered"]
    assert [e["action"] for e in review.audit_entries()] == ["propose", "route", "approve"]
    assert (Path(paths[0]) / "approved.mem").read_text(encoding="utf8").count("fact rose") == 1
