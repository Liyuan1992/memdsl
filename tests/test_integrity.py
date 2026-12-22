"""All files below are created in disposable, synthetic directories."""
import hashlib
import io
import os
from pathlib import Path

import pytest

from memdsl.integrity import (
    FileRevision, IntegrityError, file_revision, hash_prefix, matches_parts,
    tree_digest, write_utf8, read_appends, read_inputs,
)


def test_append_cursor_rechecks_exact_bytes_and_visits_only_suffix(tmp_path):
    path = tmp_path / "sample"
    path.write_bytes(b"sample\n")
    seen = []
    consume = lambda n, data: seen.append((n, data))
    first = read_appends(path, consume)
    assert first.lines == 1 and seen == [(1, b"sample\n")]
    path.write_bytes(b"sample\ntwo\r\n")
    second = read_appends(path, consume, previous=first)
    assert seen[-1] == (2, b"two\r\n") and len(seen) == 2
    assert second == read_appends(path, consume, previous=second)
    assert len(seen) == 2
    previous = path.stat()
    path.write_bytes(b"edited\ntwo\r\n")
    os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    with pytest.raises(IntegrityError, match="prefix"):
        read_appends(path, consume, previous=second)
    path.write_bytes(b"sample\ntwo\r\nincomplete")
    with pytest.raises(IntegrityError):
        read_appends(path, consume, previous=second)
    assert len(seen) == 2


def test_append_visitor_has_no_implicit_commit(tmp_path):
    path = tmp_path / "sample"
    path.write_bytes(b"line\n")
    first = read_appends(path, lambda *_: None)
    path.write_bytes(b"line\nmore\n")

    def change(number, line):
        if number == 2:
            with path.open("ab") as target:
                target.write(b"last\n")

    with pytest.raises(IntegrityError):
        read_appends(path, change, previous=first)
    result = []
    assert read_appends(path, lambda i, line: result.append(line), previous=first).lines == 3
    assert result == [b"more\n", b"last\n"]


def test_parallel_inputs_preserve_order_context_and_wait_for_peers(tmp_path):
    from contextvars import ContextVar
    from threading import Event
    state = ContextVar("scope", default=0)
    token = state.set(17)
    paths = {k: tmp_path / k for k in ("z", "a", "t")}
    closed = Event()

    def read(p):
        assert state.get() == 17
        state.set(99)
        if p.name == "a":
            raise ValueError("invalid")
        if p.name == "t":
            closed.set()

    try:
        with pytest.raises(ValueError):
            read_inputs(paths, read, workers=2)
        assert closed.is_set() and state.get() == 17
        for n in (1, 3):
            result = read_inputs(paths, lambda p: p.name, workers=n)
            assert list(result) == list(result.values()) == list(paths)
    finally:
        state.reset(token)


@pytest.mark.parametrize("mode", ["transient", "denied", "changed", "disappeared", "unrelated"])
def test_windows_delayed_replace_retries_only_an_unchanged_rename(tmp_path, monkeypatch, mode):
    from memdsl import review

    source = tmp_path / "staged"
    destination = tmp_path / "destination"
    source.write_bytes(b"next")
    destination.write_bytes(b"old")
    attempts = []
    replace = os.replace

    def blocked(src, dst):
        attempts.append(1)
        if mode == "transient" and len(attempts) == 3:
            return replace(src, dst)
        if mode == "changed":
            destination.write_bytes(b"independent")
        if mode == "disappeared":
            source.unlink()
        error = PermissionError("blocked")
        error.winerror = 1 if mode == "unrelated" else 5
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(review.time, "sleep", lambda delay: None)
        patch.setattr(review.os, "replace", blocked)
        if mode == "transient":
            review._replace_windows(str(source), str(destination))
            assert len(attempts) == 3 and destination.read_bytes() == b"next"
        else:
            with pytest.raises(PermissionError, match="blocked"):
                review._replace_windows(str(source), str(destination))
            assert len(attempts) == (6 if mode == "denied" else 1)
            assert destination.read_bytes() == (b"independent" if mode == "changed" else b"old")


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_live_windows_reader_can_release_before_the_next_replace(tmp_path, monkeypatch):
    from memdsl import review

    path = tmp_path / "proposal"
    path.write_text("before", encoding="utf8")
    original = os.replace
    attempts = []
    with path.open("rb") as handle:
        def replace(src, dst):
            attempts.append(1)
            try:
                return original(src, dst)
            except PermissionError:
                if not handle.closed:
                    assert handle.read() == b"before"
                    handle.close()
                raise

        with monkeypatch.context() as patch:
            patch.setattr(review.os, "replace", replace)
            review._atomic_write(str(path), "after")
    assert len(attempts) >= 2 and path.read_text(encoding="utf8") == "after"


def test_prefix_and_eof():
    data = b"abc" * (1 << 20)
    stream = io.BytesIO(data)
    for length in (0, 1, 1234, 2 << 20):
        start = stream.tell()
        state = hash_prefix(stream, length)
        assert state.digest() == hashlib.sha256(data[start:start + length]).digest()
        assert stream.tell() == start + length
    with pytest.raises(IntegrityError):
        hash_prefix(stream, len(data))
    for bad in (-1, False, 1.5):
        with pytest.raises(ValueError):
            hash_prefix(stream, bad)


@pytest.mark.parametrize("count", [0, 4, (1 << 20) + 1])
def test_full_revision_and_fragment_equivalence(tmp_path, count):
    path = tmp_path / "synthetic"
    raw = b"abc" * count
    path.write_bytes(raw)
    assert file_revision(path) == FileRevision(len(raw), hashlib.sha256(raw).hexdigest())
    assert matches_parts(path, [raw[:2], b"", raw[2:]], size=len(raw))
    assert matches_parts(path, [raw])
    assert not matches_parts(path, [raw], size=len(raw) + 1)
    assert not matches_parts(path, [raw, b"x"])
    if raw:
        assert not matches_parts(path, [raw[:-1]])


def test_drift_during_a_fragment_read(tmp_path):
    path = tmp_path / "source"
    path.write_bytes(b"piece")

    def parts():
        yield b"piec"
        with path.open("ab") as f:
            f.write(b"extra")
        yield b"e"

    with pytest.raises(IntegrityError):
        matches_parts(path, parts())


def test_staged_utf8_and_short_writes():
    raw = b"x" * ((1 << 20) - 1) + "藍".encode()
    target = io.BytesIO()
    write_utf8(target, raw)
    assert target.getvalue() == raw
    with pytest.raises(UnicodeError):
        write_utf8(io.BytesIO(), raw[:-1])

    class Broken:
        def write(self, block):
            return len(block) - 1

    with pytest.raises(OSError):
        write_utf8(Broken(), raw)


def test_tree_frames_order_complete_reads_and_rewrites(tmp_path):
    for count in (0, 1, 4, 200):
        for i in range(count):
            p = tmp_path / f"group{i % 3}" / str(i)
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(str(i).encode())
        if count:
            p.write_bytes(b"x" * ((1 << 20) + 2))
        for framing in ("length", "nul"):
            actual = tree_digest(tmp_path, workers=4, framing=framing)
            assert actual == tree_digest(tmp_path, framing=framing)
            expected = hashlib.sha256()
            order = Path.as_posix if framing == "length" else None
            for path in sorted((p for p in tmp_path.rglob("*") if p.is_file()), key=order):
                name = path.relative_to(tmp_path).as_posix().encode()
                data = path.read_bytes()
                if framing == "length":
                    expected.update(len(name).to_bytes(8, "big") + name)
                    expected.update(len(data).to_bytes(8, "big") + data)
                else:
                    expected.update(name + b"\0" + data + b"\0")
            assert actual == expected.hexdigest()
    mark = p.stat()
    p.write_bytes(b"y" * mark.st_size)
    os.utime(p, ns=(mark.st_atime_ns, mark.st_mtime_ns))
    assert tree_digest(tmp_path, framing="nul") != actual


def test_invalid_options_and_unsafe_links(tmp_path):
    for n in (0, -2, 33, True):
        with pytest.raises(ValueError):
            tree_digest(tmp_path, workers=n)
    with pytest.raises(ValueError):
        tree_digest(tmp_path, framing="unknown")
    target = tmp_path / "sample"
    target.write_bytes(b"sample")
    link = tmp_path / "link"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create a symlink on this host")
    with pytest.raises(IntegrityError):
        tree_digest(tmp_path)
    with pytest.raises(IntegrityError):
        file_revision(link)
