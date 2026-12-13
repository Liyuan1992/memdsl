"""Drafts use only disposable SQLite files and fictional source."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from memdsl.drafts import DraftStore


def note(name):
    return f'fact {name} {{ claim: "{name}" evidence {{ source: fiction quote: "{name}" }} }}'


RED, BLUE, GOLD = map(note, ("rose", "iris", "marigold"))
EDIT = {"actor": "gardener", "message": "Choose a flower"}


@pytest.fixture
def store(tmp_path):
    return DraftStore(tmp_path / "drafts.sqlite")


def test_persistent_snapshots_forks_noops_and_read_isolation(store, tmp_path):
    root = store.start("garden", "sample")
    assert len(root) == 64 and not store.read(root) and not store.parents(root)
    assert store.fork("copy", root) == root
    change = {"plot/α": RED + "\n"}
    version = store.commit("garden", root, change, **EDIT)
    assert store.commit("copy", root, change, **EDIT) == version
    assert store.commit("garden", version, change, **EDIT) == version
    assert store.commit("garden", version, {"absent": None}, **EDIT) == version
    assert store.merge("garden", version, version, {}, **EDIT) == version
    change.clear()
    store.read(version).clear()
    reopened = DraftStore(tmp_path / "drafts.sqlite")
    assert reopened.head("garden") == version
    assert reopened.read(version) == {"plot/α": RED + "\n"}
    assert reopened.fingerprint(version) == "sample"
    assert reopened.parents(version) == (root,)
    history = reopened.history(version)
    assert [item["head"] for item in history] == [version, root]
    assert history[0]["parents"] == (root,) and "slots" not in history[0]
    assert {k: history[0][k] for k in EDIT} == EDIT
    assert not store.read(root)
    assert list(tmp_path.iterdir()) == [tmp_path / "drafts.sqlite"]


def test_compare_and_swap_even_when_replaying_an_edit(store):
    root = store.start("garden", "sample")
    tip = store.commit("garden", root, {"bed": RED}, **EDIT)
    for changes in ({"bed": RED}, {}, {"bed": BLUE}):
        with pytest.raises(ValueError, match="stale"):
            store.commit("garden", root, changes, **EDIT)
    with pytest.raises(ValueError, match="stale"):
        store.merge("garden", root, tip, {}, **EDIT)
    assert store.head("garden") == tip


def test_only_one_concurrent_writer_can_advance_a_branch(store, tmp_path):
    root = store.start("garden", "sample")
    ready = Barrier(2, timeout=5)

    def write(color):
        db = DraftStore(tmp_path / "drafts.sqlite")
        ready.wait()
        try:
            return db.commit("garden", root, {"bed": color}, **EDIT)
        except ValueError as exc:
            assert "stale" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        heads = list(pool.map(write, (RED, BLUE)))
    assert heads.count(None) == 1
    assert store.head("garden") in heads
    assert len(store.history(store.head("garden"))) == 2


def test_three_way_merge_requires_exact_resolutions_including_deletions(store):
    root = store.start("left", "sample")
    base = store.commit("left", root, {"a": RED, "b": RED, "c": RED, "d": RED}, **EDIT)
    store.fork("right", base)
    left = store.commit("left", base, {"a": None, "b": BLUE, "c": None, "e": GOLD,
                                       "f": BLUE, "g": RED}, **EDIT)
    right = store.commit("right", base, {"a": BLUE, "b": None, "d": BLUE, "e": GOLD,
                                          "f": GOLD, "h": RED}, **EDIT)
    plan = store.preview(left, right)
    assert plan == {
        "base": base,
        "merged": {"d": BLUE, "e": GOLD, "g": RED, "h": RED},
        "conflicts": {
            "a": {"base": RED, "left": None, "right": BLUE},
            "b": {"base": RED, "left": BLUE, "right": None},
            "f": {"base": None, "left": BLUE, "right": GOLD},
        },
    }
    decisions = {"a": None, "b": GOLD, "f": BLUE}
    for invalid in ({}, {"a": None, "b": BLUE}, dict(decisions, d=RED), dict(decisions, a=1)):
        with pytest.raises(ValueError):
            store.merge("left", left, right, invalid, **EDIT)
        assert store.head("left") == left

    # Preview objects and subsequent branch changes cannot retarget the merge.
    plan["merged"].clear()
    next_right = store.commit("right", right, {"i": GOLD}, **EDIT)
    joined = store.merge("left", left, right, decisions, **EDIT)
    assert store.parents(joined) == (left, right)
    assert store.read(joined) == {"b": GOLD, "d": BLUE, "e": GOLD,
                                 "f": BLUE, "g": RED, "h": RED}
    assert store.head("right") == next_right
    assert store.preview(joined, next_right)["base"] == right
    final = store.merge("left", joined, next_right, {}, **EDIT)
    assert store.read(final) == dict(store.read(joined), i=GOLD)
    order = [row["head"] for row in store.history(final)]
    assert len(order) == len(set(order)) == 7
    for key in order:
        assert all(order.index(key) < order.index(parent) for parent in store.parents(key))


def test_merge_preserves_distinct_parents_with_identical_snapshots(store):
    root = store.start("left", "sample")
    store.fork("right", root)
    left = store.commit("left", root, {"a": RED}, **EDIT)
    right = store.commit("right", root, {"a": RED}, actor="curator", message="Choose red")
    assert left != right and store.read(left) == store.read(right)
    joined = store.merge("left", left, right, {}, **EDIT)
    assert store.parents(joined) == (left, right)
    assert store.read(joined) == store.read(left)
    assert store.preview(left, joined)["base"] == left
    assert store.preview(joined, right)["base"] == right


def test_criss_cross_merges_refuse_multiple_best_bases(store):
    root = store.start("left", "sample")
    store.fork("right", root)
    left = store.commit("left", root, {"a": RED}, **EDIT)
    right = store.commit("right", root, {"b": GOLD}, **EDIT)
    a = store.merge("left", left, right, {}, **EDIT)
    b = store.merge("right", right, left, {}, **EDIT)
    assert a != b and store.read(a) == store.read(b)
    with pytest.raises(ValueError, match="multiple best"):
        store.preview(a, b)
    with pytest.raises(ValueError, match="multiple best"):
        store.merge("left", a, b, {}, **EDIT)
    assert store.head("left") == a


@pytest.mark.parametrize("fingerprint", ["sample", "another"])
def test_separate_roots_are_never_merged(store, fingerprint):
    a = store.start("left", "sample")
    b = store.start("right", fingerprint)
    assert a != b
    with pytest.raises(ValueError, match="no common"):
        store.preview(a, b)
    with pytest.raises(ValueError, match="no common"):
        store.merge("left", a, b, {}, **EDIT)


def test_corrupt_snapshots_are_detected_without_advancing_the_head(store, tmp_path):
    root = store.start("left", "sample")
    tip = store.commit("left", root, {"a": RED}, **EDIT)
    with closing(sqlite3.connect(tmp_path / "drafts.sqlite")) as db, db:
        db.execute("UPDATE draft_versions SET body = ? WHERE head = ?", (b'{"slots":{}}', tip))
    for call in (lambda: store.read(tip), lambda: store.head("left"),
                 lambda: store.fork("right", tip), lambda: store.preview(root, tip),
                 lambda: store.history(tip), lambda: store.commit("left", tip, {}, **EDIT)):
        with pytest.raises(ValueError, match="integrity"):
            call()
    assert store.read(root) == {}


def test_invalid_requests_never_replace_a_branch(store, tmp_path):
    root = store.start("left", "sample")
    for call in (
        lambda: store.start("left", "new"), lambda: store.fork("left", root),
        lambda: store.start("", "sample"), lambda: store.start("right", " "),
        lambda: store.head("unknown"), lambda: store.fork("right", "unknown"),
        lambda: store.merge("left", root, "unknown", {}, **EDIT),
        lambda: store.commit("left", root, {"": RED}, **EDIT),
        lambda: store.commit("left", root, {"bed": "  "}, **EDIT),
        lambda: store.commit("left", root, {"bed": 1}, **EDIT),
        lambda: store.commit("left", root, {"bed": BLUE}, actor="", message="edit"),
        lambda: DraftStore(tmp_path / "sample.mem"),
    ):
        with pytest.raises(ValueError):
            call()
    assert store.head("left") == root
    assert not (tmp_path / "sample.mem").exists()
