"""Synthetic receipts and interruptions. No background writers."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from memdsl.checkpoint import (
    CheckpointStore, canonical_bytes, commit_intent, read_receipt, receipt_id,
    verify_addresses, verify_commit, verify_links, write_receipt,
)
from memdsl.integrity import IntegrityError


def sha(data):
    return hashlib.sha256(data).hexdigest()


def state(data, **updates):
    return dict(dict(version="events.v1", ledger_id="example", size=len(data),
                     verified_sha256=sha(data), pending=[["a", sha(b"first")]]),
                **updates)


def test_progress_does_not_mean_completion(tmp_path):
    source, loc = tmp_path / "input", tmp_path / "cursor"
    source.write_bytes(b"first")
    store = CheckpointStore(loc, version="events.v1")
    assert store.load(source, ledger_id="example") is None
    revision = store.save(state(b"first"), expected=None)
    assert revision == sha(loc.read_bytes())
    source.write_bytes(b"first + more")
    record = store.load(source, ledger_id="example")
    assert record.state == state(b"first")
    assert verify_addresses(record.state["pending"], lambda k: sha(b"first")) == {"a": sha(b"first")}
    assert record.revision == store.save(record.state, expected=record.revision)
    with pytest.raises(IntegrityError):
        store.load(source, ledger_id="example", limit=3)
    with pytest.raises(IntegrityError):
        store.load(source, ledger_id="other")
    with pytest.raises(IntegrityError):
        store.save(state(b"first", pending=[]), expected=None)
    with pytest.raises(IntegrityError):
        store.save(state(b"first", ledger_id="other"), expected=revision)
    with pytest.raises(IntegrityError):
        store.save(state(b"FIRST"), expected=revision)
    with pytest.raises(IntegrityError):
        store.save(state(b"fir"), expected=revision)
    new = store.save(state(source.read_bytes()), expected=revision)
    assert record.revision != new
    assert store.load(source, ledger_id="example").revision == new


@pytest.mark.parametrize("change", ["rewrite", "truncate", "cursor", "disappeared",
                                     "witness", "misbound", "version"])
def test_refuse_ambiguous_restart(tmp_path, change):
    source = tmp_path / "reference"
    source.write_bytes(b"first")
    store = CheckpointStore(tmp_path / "spot", version="events.v1")
    store.save(state(b"first"), expected=None)
    if change == "rewrite":
        source.write_bytes(b"other appended")
    elif change == "truncate":
        source.write_bytes(b"")
    elif change == "cursor":
        store.path.write_bytes(store.path.read_bytes().replace(b"example", b"another"))
    elif change == "disappeared":
        store.path.unlink()
    elif change == "witness":
        store.marker.unlink()
    elif change == "misbound":
        store.marker.write_bytes(b"changed")
    else:
        store = CheckpointStore(store.path, version="events.v2")
    with pytest.raises(IntegrityError):
        store.load(source, ledger_id="example")


def test_competing_saves_cannot_lose_an_update(tmp_path):
    path = tmp_path / "spot"
    store = CheckpointStore(path, version="events.v1")
    start = store.save(state(b"a"), expected=None)
    gate = Barrier(2)

    def advance(n):
        gate.wait()
        try:
            return store.save(state(b"a", extra=n), expected=start)
        except IntegrityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(advance, [1, 2]))
    assert results.count(None) == 1
    assert sha(path.read_bytes()) in results


def test_addressed_content_readback_and_conflicts(tmp_path):
    record = dict(kind="example", refs=["a", "b"], note="雪")
    target = tmp_path / "receipts" / "one"
    signature = receipt_id(record)
    assert write_receipt(target, record) == write_receipt(target, record) == signature
    assert read_receipt(target, signature) == record
    assert target.read_bytes() == canonical_bytes(record)
    with pytest.raises(IntegrityError):
        write_receipt(target, dict(record, note="other"))
    assert read_receipt(target, signature) == record
    with pytest.raises(IntegrityError):
        read_receipt(target, sha(b"old"))
    for data in (b'{"a":1,"a":1}', b'{"score":1e999}', b'{"b":2, "a":1}', b"[]"):
        target.write_bytes(data)
        with pytest.raises(ValueError):
            read_receipt(target, sha(data))
    with pytest.raises(ValueError):
        write_receipt(target, dict(record, score=float("nan")))


def test_full_many_to_one_link_coverage():
    good = sha(b"a")
    links = {"c": ["a", good], "d": ["a", good]}
    verify_links(links, records=["c", "d"], sources=["a"])
    for rows, records, sources in [
            (links, ["c", "d"], ["a", "b"]), (links, ["c", "d", "d"], ["a"]),
            (links, ["c"], ["a"]), ({"d": ["a", "bad"]}, ["d"], ["a"])]:
        with pytest.raises(IntegrityError):
            verify_links(rows, records=records, sources=sources)
    for pairs in [[["a", good], ["a", good]], [["b", good]], [["a", "changed"]], [["a"]]]:
        with pytest.raises(IntegrityError):
            verify_addresses(pairs, {"a": good}.get)


def test_recovery_is_only_attestation_of_a_completed_distinct_revision():
    token = commit_intent("old", "new", ["b", "a"], recoverable=True)
    saved = json.loads(canonical_bytes(token))
    verify_commit(token, revision="new", recover=True)
    assert saved == token and token["ids"] == ["a", "b"]
    for other in [dict(token, status="settled"), dict(token, ids=["b"]),
                  dict(token, version=2.0), dict(token, more=True), dict(token, seal=""),
                  commit_intent("old", "new", ["a"], recoverable=False),
                  commit_intent("new", "new", ["a"], recoverable=True)]:
        with pytest.raises(IntegrityError):
            verify_commit(other, revision="new", recover=True)
    with pytest.raises(IntegrityError):
        verify_commit(token, revision="old")
    with pytest.raises(IntegrityError):
        commit_intent("old", "new", ["a", "a"], recoverable=True)
