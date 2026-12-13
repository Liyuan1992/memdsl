"""Independent fictional work after a reviewed merge and a source revision."""
from pathlib import Path

import pytest

from memdsl.draft_review import inspect_draft, stage_draft
from memdsl.drafts import DraftStore
from memdsl.model import Workspace
from memdsl.review import ReviewStore, review_fingerprint, workspace_fingerprint
from memdsl.view import resolve_view


def fact(name, target=None):
    relation = f"supersedes: {target}" if target else ""
    return (f'fact {name} {{ claim: "door {name}" {relation} '
            'evidence { source: sample quote: "tour" } }')


NOTE = {"actor": "curator", "message": "Consult the visitor guide"}


@pytest.mark.parametrize("prior", [None, fact("prior")])
@pytest.mark.parametrize("reverse", [False, True])
def test_explicit_return_to_base_survives_a_late_third_branch(tmp_path, prior, reverse):
    store = DraftStore(tmp_path / "db.sqlite")
    root = store.start("a", "one")
    if prior is not None:
        root = store.commit("a", root, {"gate": prior}, **NOTE)
    store.fork("b", root)
    store.fork("c", root)
    a, b, c = (store.commit(n, root, {"gate":fact(n)}, **NOTE) for n in "abc")
    merged = store.merge("a", a, b, {"gate": prior}, **NOTE)
    # The resolution still matters after a reopen and an unrelated edit.
    store = DraftStore(tmp_path / "db.sqlite")
    merged = store.commit("a", merged, {"other": fact("hours")}, **NOTE)
    assert "gate" in store.preview(merged, c)["conflicts"]
    left, right, name = (c, merged, "c") if reverse else (merged, c, "a")
    with pytest.raises(ValueError, match="resolve"):
        store.merge(name, left, right, {}, **NOTE)
    resolved = store.merge(name, left, right, {"gate": prior}, **NOTE)
    assert store.read(resolved).get("gate") == prior
    assert "other" in store.read(resolved)
    # A new edit on a branch cut after resolution is unambiguous.
    store.fork("fresh", resolved)
    new = store.commit("fresh", resolved, {"gate": fact("next")}, **NOTE)
    assert store.preview(resolved, new)["merged"]["gate"] == fact("next")


def test_resolutions_propagate_from_the_second_parent(tmp_path):
    d = DraftStore(tmp_path / "db.sqlite")
    base = d.start("main", "one")
    for branch in "abc":
        d.fork(branch, base)
    a, b, c = (d.commit(n, base, {"gate":fact(n)}, **NOTE) for n in "abc")
    joined = d.merge("a", a, b, {"gate":None}, **NOTE)
    main = d.merge("main", base, joined, {}, **NOTE)
    assert "gate" in d.preview(main, c)["conflicts"]


def test_second_round_rebases_against_actual_approvals_and_checks_premises(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "seed.mem").write_text(fact("seed"), encoding="utf8")
    paths = [str(root)]
    d = DraftStore(tmp_path / "db.sqlite")
    r = ReviewStore(str(root / ".memdsl"))
    fp = workspace_fingerprint(paths)
    base = d.start("main", fp)
    d.fork("guest", base)
    first = d.commit("main", base, {"gate":fact("a", "seed")}, **NOTE)
    guest = d.commit("guest", base, {"hours":fact("schedule")}, **NOTE)

    def submit(head):
        staged = stage_draft(d, head, paths, r)
        into = str(Path(paths[0]) / "approved.mem")
        for row in staged["submissions"].values():
            pid = row["proposal_id"]
            proposal = r.get(pid)
            result = r.approve(pid, Workspace.load(paths), into, workspace_paths=paths,
                               expected_review_fingerprint=review_fingerprint(paths, proposal, into))
            assert result["ok"]

    submit(first)
    fresh = workspace_fingerprint(paths)
    assert fresh != fp
    with pytest.raises(ValueError, match="changed"):
        stage_draft(d, guest, paths, r)
    with pytest.raises(ValueError, match="decision"):
        d.rebase("main", first, fresh, {}, **NOTE)
    out = d.rebase("main", first, fresh, {"gate":None}, **NOTE)
    assert not d.read(out) and d.parents(out) == (first,)
    with pytest.raises(ValueError, match="baselines"):
        d.merge("main", out, guest, {}, **NOTE)
    with pytest.raises(ValueError, match="stale"):
        d.rebase("main", first, fresh, {"gate":None}, **NOTE)
    guest2 = d.rebase("guest", guest, fresh, d.read(guest), **NOTE)
    stale = d.commit("main", out, {"gate":fact("b","seed")}, **NOTE)
    assert "inactive_target" in inspect_draft(d, stale, paths, r)["blockers"]
    current = d.commit("main", stale, {"gate":fact("b","a")}, **NOTE)
    joined = d.merge("main", current, guest2, {}, **NOTE)
    submit(joined)
    assert {d.id for d in resolve_view(Workspace.load(paths)).authoritative} == {
        "fact:b", "fact:schedule"}
    assert first in {row["head"] for row in d.history(joined)}
