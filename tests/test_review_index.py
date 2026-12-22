"""Fictional workspaces exercise both the legacy and indexed review paths."""
import dataclasses
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from memdsl import AuditLogError, ReviewStore, Workspace
from memdsl.integrity import IntegrityError
from memdsl.review_index import (
    AuditIndex, ProposalInventory, PendingBinding, verify_pending, verify_review,
)


def item(name, claim="Turn the fictional dial"):
    return ('fact ' + name + ' { claim: "' + claim
            + '" evidence { source: fiction quote: "A sample" } }\n')


@pytest.fixture
def stage(tmp_path):
    (tmp_path / "seed.mem").write_text(item("seed", "First sample"), encoding="utf8")
    w = Workspace.load([str(tmp_path)])
    store = ReviewStore(str(tmp_path / ".memdsl"), indexed=True)
    return store, w


def create(store, w, name="amber", **kw):
    result = store.create(w, item(name, **kw), client="example")
    assert result["status"] == "pending_review"
    return store.get(result["proposal_id"])


@pytest.mark.parametrize("separator", [" ", "\r", "\n", "\r\n", "\u2028", "\u2029", "\x85"])
def test_one_format_for_both_readers(stage, separator):
    store, ws = stage
    literal = "winter" + separator + "leaves"
    proposal = create(store, ws, claim=literal)
    assert store.list(strict=True, workers=2) == store.list() == [proposal]
    assert literal.replace("\r\n", "\n").replace("\r", "\n") in proposal.source
    assert store.reject(proposal.id, reason="declined")["ok"]
    assert store.list(strict=True) == []
    assert store.list("all", strict=True) == store.list("all")
    assert verify_review(store).decisions == 1


def test_strict_inventory_is_stable_and_does_not_cache_mutable_rows(stage):
    store, ws = stage
    scan = ProposalInventory()
    assert scan.read(store) == []
    proposals = [create(store, ws, f"test{i}", claim=f"Sample {i}") for i in range(9)]
    for row in proposals[::2]:
        assert store.reject(row.id)["ok"]
    expected = store.list()
    scan.read(store, workers=4)[0].source = "mutated"
    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(lambda n: scan.read(store, workers=n), (1, 2, 4)):
            assert result == expected
    assert verify_review(store, workers=2).pending == 4
    closed = Path(proposals[0].path)
    modified = closed.stat()
    closed.write_bytes(closed.read_bytes().replace(b"rejected", b"mismatch"))
    os.utime(closed, ns=(modified.st_atime_ns, modified.st_mtime_ns))
    with pytest.raises(ValueError):
        scan.read(store)


@pytest.mark.parametrize("change", ["missing", "mismatch", "invalid", "duplicate", "empty"])
def test_bad_inventory_cannot_become_an_empty_queue(stage, change):
    store, ws = stage
    p = create(store, ws)
    create(store, ws, "olive")
    assert store.list(strict=True)
    path = Path(p.path)
    data = path.read_bytes()
    if change == "missing":
        path.unlink()
    elif change == "mismatch":
        path.write_bytes(data.replace(p.id.encode(), b"wrong"))
    elif change == "invalid":
        path.write_bytes(data.replace(b"# ---", b"# end"))
    elif change == "empty":
        path.write_bytes(b"")
    else:
        path.write_bytes(b"# status: pending\n" + data)
    with pytest.raises(ValueError):
        store.list(strict=True)
    with pytest.raises(ValueError):
        verify_review(store)


def test_missing_membership_on_a_first_scan(stage):
    store, ws = stage
    p = create(store, ws)
    Path(p.path).unlink()
    with pytest.raises(IntegrityError):
        verify_review(store)
    with pytest.raises(IntegrityError):
        store.list(strict=True)


def test_audit_refresh_decodes_only_new_rows_and_copies_results(stage):
    store, ws = stage
    observed = []
    index = AuditIndex(store.audit_path, validate_line=observed.append)
    with pytest.raises(AuditLogError):
        index.decisions()
    assert index.refresh().size == 0
    p = create(store, ws)
    assert index.refresh().lines == len(observed) == 1
    index.first("propose", p.id)["client"] = "other"
    assert index.refresh().first("propose", p.id)["client"] == "example"
    assert len(observed) == 1
    assert store.reject(p.id)["ok"]
    assert index.refresh().lines == len(observed) == 2
    index.decisions()[p.id].clear()
    assert index.decision(p.id)["action"] == "reject"
    assert store.audited_decisions() == index.decisions()
    audit = Path(store.audit_path)
    old = audit.stat()
    data = audit.read_bytes()
    audit.write_bytes(data.replace(b"example", b"another"))
    os.utime(audit, ns=(old.st_atime_ns, old.st_mtime_ns))
    with pytest.raises(AuditLogError, match="prefix"):
        index.refresh()
    with pytest.raises(AuditLogError):
        index.decision(p.id)
    audit.write_bytes(data)
    assert index.refresh().decisions() == store.audited_decisions()


@pytest.mark.parametrize("mutation", ["partial", "infinite", "duplicate_key", "proposal", "garbage"])
def test_bad_tail_never_becomes_a_validated_prefix(stage, mutation):
    store, ws = stage
    p = create(store, ws)
    path = Path(store.audit_path)
    initial = path.read_bytes()
    index = AuditIndex(path).refresh()
    entry = initial.replace(p.id.encode(), b"different")
    extra = {
        "proposal": initial,
        "partial": entry.rstrip(),
        "infinite": b'{"value":1e999,' + entry[1:],
        "duplicate_key": b'{"ts":"now",' + entry[1:],
        "garbage": b"\xff\n",
    }[mutation]
    path.write_bytes(initial + extra)
    with pytest.raises(AuditLogError):
        index.refresh()
    with pytest.raises(AuditLogError):
        store.reject(p.id)
    assert path.read_bytes() == initial + extra
    assert store.get(p.id).status == "pending"
    path.write_bytes(initial + entry)
    assert index.refresh().lines == 2


@pytest.mark.parametrize("mode", ["missing", "truncated", "replaced"])
def test_audit_identity_and_size(stage, mode):
    store, ws = stage
    create(store, ws)
    path = Path(store.audit_path)
    index = AuditIndex(path).refresh()
    if mode == "missing":
        path.unlink()
    elif mode == "truncated":
        path.write_bytes(b"")
    else:
        replacement = path.with_name("audit-copy")
        replacement.write_bytes(path.read_bytes())
        os.replace(replacement, path)
    with pytest.raises(AuditLogError):
        index.refresh()


@pytest.mark.parametrize("indexed", [False, True])
def test_decisions_do_not_pick_a_winner(stage, indexed):
    store, ws = stage
    p = create(store, ws)
    path = Path(store.audit_path)
    before = Path(p.path).read_bytes()
    assert store.reject(p.id)["ok"]
    decision = path.read_bytes().splitlines(keepends=True)[-1]
    with path.open("ab") as f:
        f.write(decision)
    Path(p.path).write_bytes(before)
    other = ReviewStore(store.staging_dir, indexed=indexed)
    with pytest.raises(AuditLogError, match="decision"):
        other.reject(p.id)
    with pytest.raises(AuditLogError):
        verify_review(other)
    assert Path(p.path).read_bytes() == before


def test_pending_binding_never_replays_or_effects_an_approval(stage, tmp_path):
    store, ws = stage
    p = create(store, ws)
    meta = json.loads(Path(store.audit_path).read_text(encoding="utf8"))
    expected = PendingBinding(p.id, p.path, p.source, meta["declaration"], p.client)
    verify_pending(store, [expected])
    for key in ("client", "declaration", "source", "proposal_id", "path"):
        with pytest.raises((IntegrityError, OSError)):
            verify_pending(store, [dataclasses.replace(expected, **{key: "other"})])
    for rows in ([], [expected, expected]):
        with pytest.raises(IntegrityError):
            verify_pending(store, rows)
    assert len(Workspace.load([str(tmp_path)]).declarations) == 1
    target = str(tmp_path / "approved.mem")
    assert store.approve(p.id, ws, target)["ok"]
    before = Path(store.audit_path).read_bytes()
    with pytest.raises(IntegrityError):
        verify_pending(store, [expected])
    assert not store.approve(p.id, ws, target)["ok"]
    assert Path(store.audit_path).read_bytes() == before
    assert len(Workspace.load([str(tmp_path)]).declarations) == 2
    assert verify_review(store).decisions == 1


def test_indexed_store_stops_on_torn_audit_before_file_write(stage):
    store, ws = stage
    create(store, ws)
    saved = os.listdir(store.proposals_dir)
    with open(store.audit_path, "ab") as stream:
        stream.write(b"{")
    with pytest.raises(AuditLogError):
        create(store, ws, name="olive")
    assert os.listdir(store.proposals_dir) == saved


def test_verify_cli_does_not_repair_or_report_missing_history_as_success(stage, tmp_path, capsys):
    from memdsl.cli import main

    store, ws = stage
    args = ["review", "verify", str(tmp_path), "--workers", "2", "--json"]
    assert main(args) != 0
    assert "no_history" in capsys.readouterr().out
    assert not Path(store.audit_path).exists()
    proposal = create(store, ws)
    store.reject(proposal.id, reason="outdated")
    audit = Path(store.audit_path)
    lines = [json.loads(line) for line in audit.read_bytes().splitlines()]
    for row in lines:
        row["ts"] = "2001-01-01T00:00:00+00:00"
    data = b"".join(json.dumps(row).encode() + b"\n" for row in lines)
    audit.write_bytes(data)
    original = Path(proposal.path).read_bytes()
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == dict(schema_version="memdsl.review.verify.v1", ok=True,
                          status="consistent", proposals=1, pending=0, decisions=1,
                          audit_entries=2, proposal_time_differences=1,
                          decision_time_differences=1)
    assert audit.read_bytes() == data and Path(proposal.path).read_bytes() == original
    for token in (b"example", b"outdated"):
        invalid = data.replace(token, b"x" * len(token))
        assert invalid != data
        audit.write_bytes(invalid)
        assert main(args) != 0
        assert "review_invalid" in capsys.readouterr().out
        assert audit.read_bytes() == invalid
    audit.write_bytes(data + data)
    assert main(args) != 0
    assert "review_invalid" in capsys.readouterr().out
    assert audit.read_bytes() == data + data


@pytest.mark.parametrize("change", ["timestamp", "decl", "extra"])
def test_verify_preserves_and_refuses_invalid_proposal_details(stage, change):
    store, ws = stage
    p = create(store, ws)
    path = Path(p.path)
    data = path.read_bytes()
    if change == "timestamp":
        data = data.replace(p.created_at.encode(), b"2011-01-01T00:00:00")
    elif change == "decl":
        data = data.replace(b"fact amber", b"fact green")
    else:
        data += item("other").encode()
    path.write_bytes(data)
    with pytest.raises(ValueError):
        verify_review(store)
    assert path.read_bytes() == data


def test_additional_validation_only_narrows_read(stage):
    store, ws = stage
    p = create(store, ws)

    def reject_line(raw):
        raise ValueError("additional policy")

    gated = ReviewStore(store.staging_dir, validate_audit_line=reject_line)
    with pytest.raises(AuditLogError, match="additional policy"):
        verify_review(gated)
    with pytest.raises(AuditLogError, match="additional policy"):
        gated.reject(p.id)
    assert store.get(p.id).status == "pending"
    assert store.get("../arbitrary") is None
