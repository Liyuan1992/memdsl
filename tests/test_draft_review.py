"""A draft merge is never an approval, even with a direct revision link."""
import pytest

from memdsl.draft_review import inspect_draft, stage_draft
from memdsl.drafts import DraftStore
from memdsl.model import Workspace
from memdsl.review import ReviewStore, review_fingerprint, workspace_fingerprint
from memdsl.view import resolve_view


def fact(name, link=""):
    return (f'fact {name} {{ claim: "fictional {name}" {link} '
            f'evidence {{ source: sample quote: "{name}" }} }}\n')


@pytest.fixture
def stores(tmp_path):
    root = tmp_path / "memory"
    root.mkdir()
    (root / "seed.mem").write_text(
        fact("prior") + fact("first", "depends_on: prior")
        + fact("second", "depends_on: first")
        + fact("draft", "status: candidate") + fact("indirect", "depends_on: draft")
        + fact("stale", "supersedes: future"), encoding="utf-8")
    paths = [str(root)]
    review = ReviewStore(str(root / ".memdsl"))
    drafts = DraftStore(tmp_path / "drafts.db")
    head = drafts.start("left", workspace_fingerprint(paths))
    drafts.fork("right", head)
    return drafts, head, paths, review, root


def edit(drafts, name, base, changes):
    return drafts.commit(name, base, changes, actor=name, message="investigate")


def test_two_readings_need_explicit_merge_then_fresh_approval(stores):
    drafts, base, paths, review, root = stores
    a = edit(drafts, "left", base, {"rule": fact("a", "supersedes: prior")})
    b = edit(drafts, "right", base, {"rule": fact("b", "supersedes: prior")})
    assert set(drafts.preview(a, b)["conflicts"]) == {"rule"}
    joined = drafts.merge("left", a, b, {"rule": fact("both", "supersedes: prior")},
                          actor="editor", message="reconcile")
    assert drafts.parents(joined) == (a, b)
    report = inspect_draft(drafts, joined, paths, review)
    assert report["blockers"] == []
    assert report["review_dependents"] == ["fact:first", "fact:second"]
    assert not (root / ".memdsl").exists()
    result = stage_draft(drafts, joined, paths, review)
    proposal = result["submissions"]["rule"]["proposal_id"]
    ws = Workspace.load(paths)
    assert "fact:both" not in {d.id for d in resolve_view(ws).authoritative}
    assert "fact:prior" in {d.id for d in resolve_view(ws).authoritative}
    target = str(root / "approved.mem")
    assert review.approve(
        proposal, ws, target, workspace_paths=paths,
        expected_review_fingerprint=review_fingerprint(paths, review.get(proposal), target),
    )["ok"]
    assert {d.id for d in resolve_view(Workspace.load(paths)).authoritative} == {
        "fact:both", "fact:first", "fact:second", "fact:indirect", "fact:stale"}
    with pytest.raises(ValueError, match="workspace changed"):
        stage_draft(drafts, joined, paths, review)


@pytest.mark.parametrize("entries,reason", [
    ({"one": fact("dup"), "two": fact("dup")}, "duplicate_id"),
    ({"one": fact("a", "supersedes: prior"), "two": fact("b", 'supersedes: "fact:prior"')},
     "competing_revisions"),
    ({"one": fact("a", "supersedes: prior"), "two": fact("b", "depends_on: first")},
     "retired_dependency"),
    ({"one": fact("a", "conflicts_with: prior")}, "explicit_conflict"),
    ({"one": fact("a", "depends_on: draft")}, "inactive_dependency"),
    ({"one": fact("a", "depends_on: indirect")}, "inactive_dependency"),
    ({"one": fact("future")}, "unavailable_declaration"),
    ({"one": fact("a", "supersedes: draft")}, "inactive_target"),
    ({"one": fact("a", "supersedes: prior status: candidate")}, "ineffective_revision"),
    ({"one": fact("a", "supersedes: prior valid_until: 2001-01-01")}, "ineffective_revision"),
    ({"one": fact("a") + fact("b")}, "single_declaration_required"),
    ({"one": "module elsewhere\n" + fact("a")}, "file_directive"),
    ({"one": "fact broken {"}, "parse_error"),
])
def test_preflight_prevents_partial_submission(stores, entries, reason):
    drafts, base, paths, review, root = stores
    head = edit(drafts, "left", base, {"zero": fact("independent"), **entries})
    report = inspect_draft(drafts, head, paths, review)
    assert reason in report["blockers"]
    with pytest.raises(ValueError, match="blocked"):
        stage_draft(drafts, head, paths, review)
    assert not (root / ".memdsl").exists()


def test_independent_merge_submits_two_never_approves(stores):
    drafts, base, paths, review, root = stores
    a = edit(drafts, "left", base, {"one": fact("a")})
    b = edit(drafts, "right", base, {"two": fact("b")})
    merged = drafts.merge("left", a, b, {}, actor="editor", message="combine")
    assert len(stage_draft(drafts, merged, paths, review)["submissions"]) == 2
    assert not (root / "approved.mem").exists()
    assert workspace_fingerprint(paths) == drafts.fingerprint(merged)
