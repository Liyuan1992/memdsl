"""Private draft history, independent of source discovery and review.

The host owns the database file, declaration validation and slot identities.
Snapshots are immutable, content-addressed values. Hashes detect corruption
relative to a known head, not an attacker who can replace the entire store.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from typing import Optional

from memdsl._wire import canonical_bytes


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _patch(slots, changes):
    result = slots.copy()
    for key, source in changes.items():
        _text(key, "slot")
        if source is None:
            result.pop(key, None)
        else:
            result[key] = _text(source, "draft source")
    return result


def _load(db, head):
    row = db.execute("SELECT body FROM draft_versions WHERE head = ?",
                     (_text(head, "head"),)).fetchone()
    if row is None:
        raise ValueError("unknown draft head")
    raw = row[0]
    if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != head:
        raise ValueError("draft version integrity check failed")
    return json.loads(raw)


def _save(db, **record):
    raw = canonical_bytes(record)
    head = hashlib.sha256(raw).hexdigest()
    inserted = db.execute(
        "INSERT OR IGNORE INTO draft_versions(head, body) VALUES (?, ?)", (head, raw))
    if not inserted.rowcount:
        # Identical edits on two branches may legitimately share a version.
        _load(db, head)
    return head


def _branch(db, name):
    row = db.execute("SELECT head FROM draft_branches WHERE name = ?",
                     (_text(name, "branch"),)).fetchone()
    if row is None:
        raise ValueError("unknown draft branch")
    return row[0]


def _create(db, name, head):
    if not db.execute("INSERT OR IGNORE INTO draft_branches(name, head) VALUES (?, ?)",
                      (_text(name, "branch"), head)).rowcount:
        raise ValueError("draft branch already exists")
    return head


def _history(db, head):
    """Iterative postorder. Retain only metadata, even for long histories."""
    pending, seen, ordered = [_text(head, "head")], {}, {}
    while pending:
        key = pending[-1]
        if key in seen:
            pending.pop()
            ordered[key] = seen[key]
            continue
        record = _load(db, key)
        record.pop("slots")
        record.pop("decisions", None)
        record.pop("root", None)
        record.update(head=key, parents=tuple(record["parents"]))
        seen[key] = record
        pending.extend(record["parents"])
    return ordered


def _preview(db, left_head, right_head):
    left = _history(db, left_head)
    right = _history(db, right_head)
    common = left.keys() & right.keys()
    # Every ancestor of a common version is common. Removing all direct
    # parents therefore leaves precisely the maximal common versions.
    best = common - {p for key in common for p in left[key]["parents"]}
    if not best:
        raise ValueError("no common draft ancestor")
    if len(best) != 1:
        raise ValueError("multiple best common draft ancestors")
    base = best.pop()
    if left[left_head]["fingerprint"] != right[right_head]["fingerprint"]:
        raise ValueError("different workspace baselines, rebase both drafts first")
    records = [_load(db, key) for key in (base, left_head, right_head)]
    old, ours, theirs = (r["slots"] for r in records)
    original, left_decisions, right_decisions = (r.get("decisions", {}) for r in records)
    merged, conflicts = {}, {}
    for key in sorted(old.keys() | ours.keys() | theirs.keys()):
        before, a, b = old.get(key), ours.get(key), theirs.get(key)
        # An explicit merge resolution may return the base value, including
        # absence. Do not let an older third branch undo that decision.
        changed_a = a != before or left_decisions.get(key) != original.get(key)
        changed_b = b != before or right_decisions.get(key) != original.get(key)
        if a != b and changed_a and changed_b:
            conflicts[key] = {"base": before, "left": a, "right": b}
        else:
            value = a if changed_a else b
            if value is not None:
                merged[key] = value
    return {"base": base, "merged": merged, "conflicts": conflicts}


class DraftStore:
    """Named branches over a trusted local SQLite file, with no approval path."""

    def __init__(self, path):
        filename = _text(os.fspath(path), "database path")
        reserved = (".mem", ".mem.proposal")
        if filename == ":memory:" or any(
                p.lower().endswith(reserved) for p in (filename, os.path.realpath(filename))):
            raise ValueError("use a dedicated draft database file")
        self.path = os.path.abspath(filename)
        with self._transaction(write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS draft_versions ("
                       "head TEXT PRIMARY KEY, body BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS draft_branches ("
                       "name TEXT PRIMARY KEY, head TEXT NOT NULL REFERENCES draft_versions(head))")

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def start(self, name: str, fingerprint: str) -> str:
        """Create a distinct empty root even if the same workspace is reused."""
        with self._transaction(write=True) as db:
            head = _save(db, root=uuid.uuid4().hex, fingerprint=_text(fingerprint, "fingerprint"),
                         slots={}, parents=(), actor="", message="")
            return _create(db, name, head)

    def fork(self, name: str, from_head: str) -> str:
        with self._transaction(write=True) as db:
            _load(db, from_head)
            return _create(db, name, from_head)

    def head(self, name: str) -> str:
        with self._transaction() as db:
            head = _branch(db, name)
            _load(db, head)
            return head

    def read(self, head: str) -> dict[str, str]:
        with self._transaction() as db:
            return _load(db, head)["slots"]

    def fingerprint(self, head: str) -> str:
        with self._transaction() as db:
            return _load(db, head)["fingerprint"]

    def parents(self, head: str) -> tuple[str, ...]:
        with self._transaction() as db:
            return tuple(_load(db, head)["parents"])

    def history(self, head: str) -> list[dict]:
        """Return each reachable version once, children before parents."""
        with self._transaction() as db:
            return list(reversed(_history(db, head).values()))

    def preview(self, left_head: str, right_head: str) -> dict:
        with self._transaction() as db:
            return _preview(db, left_head, right_head)

    def commit(self, name: str, expected: str, changes: dict[str, Optional[str]], *,
               actor: str, message: str) -> str:
        return self._advance(name, expected, changes, actor, message)

    def merge(self, name: str, expected: str, other_head: str,
              resolutions: dict[str, Optional[str]], *, actor: str, message: str) -> str:
        return self._advance(name, expected, resolutions, actor, message,
                             other=_text(other_head, "other head"))

    def rebase(self, name: str, expected: str, fingerprint: str,
               resolutions: dict[str, Optional[str]], *, actor: str, message: str) -> str:
        """Reconsider every draft slot on a changed source baseline.

        Callers must explicitly carry forward, rewrite or drop every slot.
        This preserves the original parent and never stages any changes.
        Inspection and approval revalidate the new source independently.
        """
        return self._advance(name, expected, resolutions, actor, message,
                             baseline=_text(fingerprint, "fingerprint"))

    def _advance(self, name, expected, changes, actor, message, *, other=None, baseline=None):
        _text(actor, "actor")
        _text(message, "message")
        if not isinstance(changes, dict):
            raise ValueError("changes must be a dictionary")
        changes = changes.copy()
        with self._transaction(write=True) as db:
            # BEGIN IMMEDIATE holds the writer lock throughout comparison,
            # resolution and publication, including the no-op path.
            if _branch(db, name) != expected:
                raise ValueError("stale draft head")
            current = _load(db, expected)
            slots, parents = current["slots"], (expected,)
            decisions = current.get("decisions", {}).copy()
            fingerprint = current["fingerprint"]
            if baseline is not None:
                if baseline == fingerprint or changes.keys() != slots.keys():
                    raise ValueError("rebase needs a new baseline and one decision per slot")
                fingerprint = baseline
            if other is not None:
                plan = _preview(db, expected, other)
                if changes.keys() != plan["conflicts"].keys():
                    raise ValueError("resolve exactly the conflicting draft slots")
                slots = plan["merged"]
                if other != expected:
                    parents = (expected, other)
                    original = _load(db, plan["base"]).get("decisions", {})
                    incoming = _load(db, other).get("decisions", {})
                    for key, marker in incoming.items():
                        if decisions.get(key) == original.get(key):
                            decisions[key] = marker
                        elif marker not in (original.get(key), decisions.get(key)):
                            decisions[key] = hashlib.sha256(canonical_bytes([parents, key])).hexdigest()
            if other is not None or baseline is not None:
                for key, value in changes.items():
                    decisions[key] = hashlib.sha256(canonical_bytes(
                        [parents, key, value, fingerprint])).hexdigest()
            updated = _patch(slots, changes)
            if baseline is None and len(parents) == 1 and updated == current["slots"]:
                return expected
            head = _save(db, slots=updated, parents=parents, fingerprint=fingerprint, decisions=decisions,
                         actor=actor, message=message)
            moved = db.execute("UPDATE draft_branches SET head = ? WHERE name = ? AND head = ?",
                               (head, name, expected))
            if moved.rowcount != 1:
                raise ValueError("stale draft head")
            return head
