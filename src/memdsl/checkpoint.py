"""Content-addressed receipts, append-only input checkpoints and commit evidence.

The caller owns authorization, source identity, the transaction lock that spans
external stores, and the decision to proceed. No code here invokes a model,
starts a job, replays an operation or grants approval.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional

from memdsl.integrity import IntegrityError, PathLike, _ordinary, _stable_file, hash_prefix
from memdsl.review import _atomic_write, _exclusive_file_lock, _strict_json


def canonical_bytes(value: object) -> bytes:
    """Deterministic compact UTF-8 JSON for receipts, without non-finite values."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def receipt_id(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _check(condition, reason):
    if not condition:
        raise IntegrityError(reason)


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _hash(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def _path(path):
    path = Path(path).absolute()
    _check(path.resolve() == path and not path.is_symlink(), "redirected storage path")
    return path


def _bytes(path):
    with _stable_file(path) as (stream, info):
        data = stream.read()
        _check(len(data) == info.st_size, "incomplete read")
        return data


def _decode(data):
    obj = _strict_json(data.decode("utf-8"))
    _check(isinstance(obj, dict) and canonical_bytes(obj) == data, "non-canonical record")
    return obj


def read_receipt(path: PathLike, expected: str) -> dict:
    """Read one canonical object only if its exact content matches the reference."""
    _check(_hash(expected), "invalid receipt id")
    data = _bytes(_path(path))
    _check(hashlib.sha256(data).hexdigest() == expected, "receipt content mismatch")
    return _decode(data)


def write_receipt(path: PathLike, value: dict) -> str:
    """Publish a complete record without replacing an existing file.

    Requires a filesystem with hard links. A conflicting existing record is
    an error, even if its path happens to be the expected content address.
    """
    target = _path(path)
    data = canonical_bytes(value)
    _decode(data)
    key = hashlib.sha256(data).hexdigest()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(target):
        fd, filename = tempfile.mkstemp(dir=target.parent, prefix=".receipt-")
        try:
            with os.fdopen(fd, "wb") as stream:
                if stream.write(data) != len(data):
                    raise OSError("short receipt write")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(filename, target)
            except FileExistsError:
                pass
        finally:
            os.unlink(filename)
    read_receipt(target, key)
    return key


def verify_addresses(pairs: Iterable, digest_at: Callable[[str], str]) -> dict:
    """Check every deferred address against the caller's verified source view."""
    result = {}
    for pair in pairs:
        _check(isinstance(pair, (list, tuple)) and len(pair) == 2, "invalid address pair")
        key, expected = pair
        _check(_name(key) and key not in result and _hash(expected), "ambiguous address")
        _check(digest_at(key) == expected, "addressed evidence changed")
        result[key] = expected
    return result


def verify_links(links: Mapping, *, records: Iterable[str], sources: Iterable[str]) -> None:
    """Require complete record-to-source coverage with one digest per record."""
    keys = list(records)
    source_ids = set(sources)
    _check(all(map(_name, keys)) and len(set(keys)) == len(keys)
           and set(links) == set(keys), "incomplete record links")
    seen = set()
    for link in links.values():
        _check(isinstance(link, (list, tuple)) and len(link) == 2 and _name(link[0])
               and _hash(link[1]), "invalid evidence link")
        seen.add(link[0])
    _check(seen == source_ids, "incomplete source coverage")


@dataclass(frozen=True)
class Checkpoint:
    state: dict
    revision: str


class CheckpointStore:
    """A checksummed byte cursor and caller-defined deferred evidence.

    The cursor proves the source prefix only. The consumer must independently
    verify each pending address and terminal receipt before omitting work.
    The initialization marker makes a missing previously initialized cursor
    visible. Removing both files requires independent backup detection.
    """

    def __init__(self, path: PathLike, *, version: str,
                 marker: Optional[PathLike] = None) -> None:
        _check(_name(version) and len(version.splitlines()) == 1, "invalid version")
        self.path = _path(path)
        self.marker = _path(marker if marker is not None else str(self.path) + ".initialized")
        self.lock = _path(str(self.path) + ".lock")
        _check(self.marker.parent == self.path.parent
               and len({self.marker, self.lock, self.path}) == 3, "invalid checkpoint layout")
        self.version = version
        self._witness = (version + "\n").encode()

    def _record(self):
        for p in (self.path, self.marker, self.lock):
            _path(p)
        marked = os.path.lexists(self.marker)
        if marked:
            _check(_bytes(self.marker) == self._witness, "invalid initialization marker")
        if not os.path.lexists(self.path):
            _check(not marked, "missing initialized checkpoint")
            return None
        _check(marked, "missing initialization marker")
        data = _bytes(self.path)
        value = _decode(data)
        state = value.get("state")
        _check(set(value) == {"sha256", "state"} and isinstance(state, dict)
               and receipt_id(state) == value["sha256"], "damaged checkpoint")
        self._validate(state)
        return Checkpoint(state, hashlib.sha256(data).hexdigest())

    def _validate(self, state):
        _check(state.get("version") == self.version and _name(state.get("ledger_id"))
               and type(state.get("size")) is int and state["size"] >= 0
               and _hash(state.get("verified_sha256")), "invalid checkpoint identity")

    def load(self, source: PathLike, *, ledger_id: str, limit: Optional[int] = None
             ) -> Optional[Checkpoint]:
        """Verify the exact stored prefix even if the source has since grown."""
        prior = self._record()
        if prior is None:
            return None
        state = prior.state
        n = state["size"]
        _check(state["ledger_id"] == ledger_id and (limit is None or
               (type(limit) is int and n <= limit)), "unexpected checkpoint source or size")
        path = _path(source)
        # Later appends may continue while this exact historical prefix is read.
        # Replacing the carrier, shrinking it or changing the prefix is unsafe.
        before = path.lstat()
        _ordinary(before)
        identity = before.st_dev, before.st_ino
        with path.open("rb", buffering=0) as stream:
            opened = os.fstat(stream.fileno())
            _check((opened.st_dev, opened.st_ino) == identity and opened.st_size >= n,
                   "truncated or replaced checkpoint input")
            _check(hash_prefix(stream, n).hexdigest() == state["verified_sha256"],
                   "checkpoint prefix changed")
            for current in (os.fstat(stream.fileno()), path.lstat()):
                _ordinary(current)
                _check((current.st_dev, current.st_ino) == identity
                       and current.st_size >= max(before.st_size, opened.st_size),
                       "checkpoint input changed")
        return prior

    def save(self, state: dict, *, expected: Optional[str]) -> str:
        """Save an already verified source view, checking the prior revision."""
        encoded = canonical_bytes(dict(state=state, sha256=receipt_id(state)))
        state = _decode(encoded)["state"]
        self._validate(state)
        _path(self.lock)
        with _exclusive_file_lock(str(self.lock)):
            prior = self._record()
            _check((prior.revision if prior else None) == expected, "stale checkpoint")
            if prior is not None:
                _check(state["ledger_id"] == prior.state["ledger_id"]
                       and state["size"] >= prior.state["size"], "checkpoint regression")
                if state["size"] == prior.state["size"]:
                    _check(state["verified_sha256"] == prior.state["verified_sha256"],
                           "checkpoint rewrite")
            else:
                with self.marker.open("xb") as out:
                    if out.write(self._witness) != len(self._witness):
                        raise OSError("short initialization marker")
                    out.flush()
                    os.fsync(out.fileno())
            digest = hashlib.sha256(encoded).hexdigest()
            if expected != digest:
                _atomic_write(str(self.path), encoded.decode("utf-8"))
            final = self._record()
            _check(final is not None and final.revision == digest, "checkpoint readback failed")
            return digest


def commit_intent(before: str, expected: str, ids: Iterable[str], *, recoverable: bool) -> dict:
    """Prepare a v2 cross-store commit description. The caller persists it."""
    names = list(ids)
    _check(_name(before) and _name(expected)
           and type(recoverable) is bool and names and all(map(_name, names))
           and len(set(names)) == len(names), "invalid commit intent")
    state = dict(version=2, status="applying", before=before, expected=expected,
                 ids=sorted(names), recoverable=recoverable)
    return dict(state, seal=receipt_id(state))


def verify_commit(record: dict, *, revision: str, recover: bool = False) -> None:
    """Check intent integrity and resulting revision. Never execute or retry it."""
    _check(isinstance(record, dict) and type(record.get("recoverable")) is bool
           and type(record.get("ids")) is list and type(recover) is bool,
           "invalid commit record")
    token = commit_intent(record.get("before"), record.get("expected"), record["ids"],
                          recoverable=record["recoverable"])
    _check(canonical_bytes(token) == canonical_bytes(record)
           and revision == token["expected"] and
           (not recover or (token["recoverable"] and token["before"] != revision)),
           "unverified or ambiguous commit")
