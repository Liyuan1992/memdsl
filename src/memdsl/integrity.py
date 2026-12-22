"""Bounded byte checks for review stores, evidence and derived indexes.

Callers supply authorized paths and coordinate cooperating writers. Neither a
size nor a timestamp is a substitute for reading the bytes. The checks detect
ordinary concurrent changes; they are not filesystem transactions.
"""
from __future__ import annotations

import codecs
import hashlib
import os
import stat
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator, Mapping, Optional, Union

PathLike = Union[str, os.PathLike]
_BLOCK = 1024 * 1024


class IntegrityError(ValueError):
    """An observed input is inconsistent, ambiguous or changing."""


@dataclass(frozen=True)
class FileRevision:
    size: int
    sha256: str


def hash_prefix(stream: BinaryIO, size: int):
    """Hash exactly *size* bytes at the cursor. Return an extendable hash."""
    if type(size) is not int or size < 0:
        raise ValueError("invalid prefix size")
    result = hashlib.sha256()
    block = memoryview(bytearray(min(size, _BLOCK)))
    while size:
        n = stream.readinto(block[:size])
        if not n:
            raise IntegrityError("truncated prefix")
        result.update(block[:n])
        size -= n
    return result


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _matches(mark, path_mark):
    # Some platforms provide birth time for a directory entry and change
    # time for a descriptor. Only compare ctime between like observations.
    return (mark[2:4] == path_mark[2:4]
            and (not path_mark[1] or mark[:2] == path_mark[:2]))


def _ordinary(info, *, directory=False):
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise IntegrityError("expected an ordinary directory" if directory else
                             "expected an ordinary file")


@contextmanager
def _stable_file(path: Path, *, buffered=True) -> Iterator[tuple]:
    """Compare the path and descriptor on both sides of a complete operation."""
    before = path.lstat()
    _ordinary(before)
    try:
        handle = path.open("rb", buffering=-1 if buffered else 0)
    except FileNotFoundError as exc:
        raise IntegrityError("file disappeared while opening") from exc
    with handle as stream:
        mark = _stamp(os.fstat(stream.fileno()))
        if not _matches(mark, _stamp(before)):
            raise IntegrityError("file changed while opening")
        yield stream, before
        try:
            final = path.lstat()
        except FileNotFoundError as exc:
            raise IntegrityError("file disappeared during read") from exc
        if _stamp(os.fstat(stream.fileno())) != mark or _stamp(final) != _stamp(before):
            raise IntegrityError("file changed during read")


@dataclass(frozen=True)
class LineCursor:
    """An in-process checkpoint returned by read_appends for one verified log."""
    path: Path
    identity: tuple
    size: int
    lines: int
    sha256: str


def read_appends(path: PathLike, consume: Callable[[int, bytes], None], *,
                 previous: Optional[LineCursor] = None) -> LineCursor:
    """Validate the prefix and visit complete new binary lines in file order.

    The visitor receives the one-based line number and exact bytes including
    LF. Stage its effects privately. Publish them only after this function
    returns, as a later line or the final stability check can still fail.
    Use only cursors returned for this same file and keep the writer locked.
    """
    name = Path(path).absolute()
    if name.resolve() != name:
        raise IntegrityError("redirected append log")
    with _stable_file(name) as (stream, info):
        identity = info.st_dev, info.st_ino
        number = 0
        if previous is None:
            state = hashlib.sha256()
        else:
            if previous.path != name or previous.identity != identity:
                raise IntegrityError("append log was replaced")
            if info.st_size < previous.size:
                raise IntegrityError("append log was truncated")
            state = hash_prefix(stream, previous.size)
            if state.hexdigest() != previous.sha256:
                raise IntegrityError("append log prefix changed")
            number = previous.lines
        for raw in stream:
            number += 1
            if not raw.endswith(b"\n"):
                raise IntegrityError(f"partial log line {number}")
            state.update(raw)
            consume(number, raw)
        if stream.tell() != info.st_size:
            raise IntegrityError("incomplete append log read")
    return LineCursor(name, identity, info.st_size, number, state.hexdigest())


def read_inputs(inputs: Mapping[str, PathLike], read: Callable, *, workers: int = 1) -> dict:
    """Read a small named input set in order, preserving caller context.

    Wait for every submitted reader to close even if a peer fails. Callers
    choose the complete set and supply the appropriate verification per path.
    """
    pairs = [(name, Path(path)) for name, path in inputs.items()]
    if _workers(workers) == 1 or len(pairs) < 2:
        return {k: read(path) for k, path in pairs}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [(name, pool.submit(copy_context().run, read, path)) for name, path in pairs]
        return {name: job.result() for name, job in jobs}


def file_revision(path: PathLike) -> FileRevision:
    """Return the complete size and SHA-256 of one ordinary file."""
    with _stable_file(Path(path), buffered=False) as (stream, info):
        digest = hash_prefix(stream, info.st_size)
        if stream.read(1):
            raise IntegrityError("file grew during read")
        return FileRevision(info.st_size, digest.hexdigest())


def matches_parts(path: PathLike, parts: Iterable[bytes], *, size: Optional[int] = None) -> bool:
    """Compare a file with concatenated fragments, without materializing a copy."""
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError("invalid size")
    with _stable_file(Path(path)) as (stream, info):
        if size is not None and info.st_size != size:
            return False
        for part in parts:
            if not isinstance(part, bytes):
                raise TypeError("byte fragments required")
            view = memoryview(part)
            for start in range(0, len(view), _BLOCK):
                chunk = view[start:start + _BLOCK]
                if stream.read(len(chunk)) != chunk:
                    return False
        return stream.tell() == info.st_size and not stream.read(1)


def write_utf8(stream: BinaryIO, data: bytes) -> None:
    """Stream UTF-8 to a disposable staging handle. On any error discard it."""
    if not isinstance(data, bytes):
        raise TypeError("bytes required")
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    view = memoryview(data)
    for pos in range(0, len(data), _BLOCK):
        block = view[pos:pos + _BLOCK]
        decoder.decode(block)
        if stream.write(block) != len(block):
            raise OSError("short write")
    decoder.decode(b"", final=True)


def _inventory(root: Path, *, suffix=None):
    _ordinary(root.lstat(), directory=True)
    stack = [(root, None)]
    files = {}
    while stack:
        folder, parent = stack.pop()
        with os.scandir(folder) as entries:
            for item in entries:
                if suffix is not None and not item.name.endswith(suffix):
                    continue
                info = item.stat(follow_symlinks=False)
                if suffix is None and stat.S_ISDIR(info.st_mode):
                    _ordinary(info, directory=True)
                    child = parent / item.name if parent else Path(item.name)
                    stack.append((item.path, child))
                else:
                    _ordinary(info)
                    name = parent / item.name if parent else Path(item.name)
                    if name in files:
                        raise IntegrityError("duplicate file")
                    files[name] = _stamp(info)
    return files


def _workers(value):
    if type(value) is not int or not 1 <= value <= 32:
        raise ValueError("workers must be an integer between 1 and 32")
    return value


def _ordered_map(items, read, workers, sizes):
    """Bound buffered data and futures even on Python without map buffersize."""
    if _workers(workers) == 1 or len(items) <= 1:
        yield from map(read, items)
        return

    def batches():
        batch = []
        size = 0
        for name in items:
            n = sizes[name][2]
            if batch and (len(batch) >= 128 or size + n > 2 * _BLOCK):
                yield batch
                batch = []
                size = 0
            batch.append(name)
            size += n
        if batch:
            yield batch

    def group(batch):
        return [read(name) for name in batch]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = deque()
        for batch in batches():
            pending.append(pool.submit(group, batch))
            if len(pending) >= 2 * workers:
                yield from pending.popleft().result()
        for job in pending:
            yield from job.result()


def _read_small(root, name, expected):
    # A Windows DirEntry may omit inode/device numbers. Check the actual
    # descriptor against its own initial identity as well as the directory.
    with open(os.path.join(root, name), "rb", buffering=0) as stream:
        if expected[1]:
            info = os.fstat(stream.fileno())
            _ordinary(info)
            mark = _stamp(info)
            if not _matches(mark, expected):
                raise IntegrityError("file changed before reading")
        data = stream.read(expected[2] + 1)
        if len(data) != expected[2] or (expected[1] and _stamp(os.fstat(stream.fileno())) != mark):
            raise IntegrityError("file changed during read")
        return data


def tree_digest(directory: PathLike, *, workers: int = 1, framing: str = "length") -> str:
    """Fingerprint relative file names and complete contents, ignoring empty dirs.

    The default uses UTF-8 paths in lexical order and unsigned 64-bit lengths.
    The optional 'nul' format is solely for pre-existing text stores using
    native Path order and path-NUL-data-NUL. Never use that format for new
    binary stores. Symlinks and special files are rejected.
    """
    if framing not in ("length", "nul"):
        raise ValueError("unexpected framing")
    root = Path(directory).absolute()
    before = _inventory(root)
    names = sorted(before, key=Path.as_posix if framing == "length" else None)
    result = hashlib.sha256()
    _workers(workers)

    def small(name):
        if before[name][2] <= _BLOCK:
            return _read_small(root, name, before[name])
        return None

    for name, data in zip(names, _ordered_map(names, small, workers, before)):
        label = name.as_posix().encode("utf-8")
        size = before[name][2]
        if framing == "length":
            result.update(len(label).to_bytes(8, "big"))
            result.update(label)
            result.update(size.to_bytes(8, "big"))
        else:
            result.update(label + b"\0")
        if data is not None:
            result.update(data)
        else:
            with _stable_file(root / name) as (stream, info):
                if not _matches(_stamp(info), before[name]):
                    raise IntegrityError("large file changed before reading")
                for part in iter(lambda: stream.read(_BLOCK), b""):
                    result.update(part)
                if stream.tell() != size:
                    raise IntegrityError("incomplete file")
        if framing == "nul":
            result.update(b"\0")
    if _inventory(root) != before:
        raise IntegrityError("directory changed during read")
    return result.hexdigest()
