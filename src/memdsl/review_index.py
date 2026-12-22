"""Rebuildable review indexes. No decisions, approvals, or source writes here."""
from __future__ import annotations

import copy
import hashlib
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Callable, Dict, List, Optional, Sequence

from memdsl.integrity import (
    IntegrityError, PathLike, _inventory, _ordered_map, _read_small,
    _stable_file, _workers, read_appends,
)
from memdsl.review import (
    PROPOSAL_STATUSES, PROPOSAL_SUFFIX, AuditLogError, Proposal,
    ReviewStore, _declaration_id, _decode_audit_entry, _parse_proposal_text,
)


class AuditIndex:
    """Append-aware index of a single audit log.

    Call refresh() before consulting a snapshot. Each refresh reads the whole
    prefix and validates only new lines. A failed refresh invalidates all public
    lookups until a successful refresh. The optional validator may reject a
    line by raising ValueError, but cannot alter a native audit object.
    """

    def __init__(self, path: PathLike, *, require_existing: bool = False,
                 validate_line: Optional[Callable[[bytes], None]] = None) -> None:
        self._path = Path(path).absolute()
        self._require_existing = require_existing
        self._validator = validate_line
        self._lock = RLock()
        self._cursor = None
        self._first: Dict[tuple, dict] = {}
        self._decisions: Dict[str, dict] = {}
        self._ready = False

    def _check(self):
        if not self._ready:
            raise AuditLogError("refresh the audit index before reading it")

    @property
    def size(self) -> int:
        with self._lock:
            self._check()
            return self._cursor.size if self._cursor else 0

    @property
    def lines(self) -> int:
        with self._lock:
            self._check()
            return self._cursor.lines if self._cursor else 0

    def first(self, action: str, proposal_id: str) -> Optional[dict]:
        with self._lock:
            self._check()
            return copy.deepcopy(self._first.get((action, proposal_id)))

    def decision(self, proposal_id: str) -> Optional[dict]:
        with self._lock:
            self._check()
            return copy.deepcopy(self._decisions.get(proposal_id))

    def decisions(self) -> Dict[str, dict]:
        with self._lock:
            self._check()
            return copy.deepcopy(self._decisions)

    def refresh(self) -> AuditIndex:
        with self._lock:
            self._ready = False
            try:
                self._extend()
            except AuditLogError:
                raise
            except (OSError, ValueError) as exc:
                raise AuditLogError(f"cannot refresh review audit: {exc}") from exc
            self._ready = True
            return self

    def _extend(self):
        try:
            self._path.lstat()
        except FileNotFoundError:
            if self._cursor is not None or self._require_existing:
                raise AuditLogError("missing review audit")
            return
        additions = {}
        decisions = {}

        def accept(number, raw):
            try:
                event = _decode_audit_entry(raw.decode("utf-8"))
                if self._validator is not None:
                    self._validator(raw)
            except ValueError as exc:
                raise AuditLogError(f"invalid audit record: {exc}", line=number) from exc
            pid = event["proposal_id"]
            action = event["action"]
            key = action, pid
            if action == "propose" and (key in self._first or key in additions):
                raise AuditLogError("duplicate proposal", line=number)
            if action in ("approve", "reject"):
                if pid in self._decisions or pid in decisions:
                    raise AuditLogError("duplicate or conflicting decision", line=number)
                if ("propose", pid) not in self._first and ("propose", pid) not in additions:
                    raise AuditLogError("decision without a proposal", line=number)
                decisions[pid] = event
            if key not in self._first:
                additions.setdefault(key, event)

        cursor = read_appends(self._path, accept, previous=self._cursor)
        if self._require_existing and not cursor.size:
            raise AuditLogError("empty review audit")
        self._first.update(additions)
        self._decisions.update(decisions)
        self._cursor = cursor

    def _check_inventory(self, rows):
        with self._lock:
            self._check()
            ids = {pid for action, pid in self._first if action == "propose"}
            if ids != {p.id for p in rows} or len(ids) != len(rows):
                raise IntegrityError("proposal membership differs from audit")
            staged_times = decided_times = 0
            for proposal in rows:
                staged = self._first["propose", proposal.id]
                if (proposal.client != (staged.get("client") or "")
                        or proposal.reason != (staged.get("reason") or "")):
                    raise IntegrityError("proposal fields differ from audit")
                if _declaration_id(proposal.source, single=True) != staged["declaration"]:
                    raise IntegrityError("proposal declaration differs from audit")
                for stamp in (proposal.created_at, proposal.decided_at):
                    if stamp and datetime.fromisoformat(stamp).tzinfo is None:
                        raise IntegrityError("proposal timestamp requires a timezone")
                staged_times += int(proposal.created_at != staged["ts"])
                event = self._decisions.get(proposal.id)
                status = "pending" if not event else (
                    "approved" if event["action"] == "approve" else "rejected")
                if status != proposal.status:
                    raise IntegrityError("proposal status differs from audit")
                if (proposal._pending_approval is not None
                        or (not event and proposal.decided_at)
                        or (event and not proposal.decided_at)):
                    raise IntegrityError("unfinished or incomplete decision")
                if status == "approved" and event["declaration"] != staged["declaration"]:
                    raise IntegrityError("approved declaration differs from proposal")
                if proposal.merged_into != ((event or {}).get("into") or ""):
                    raise IntegrityError("approval destination differs from audit")
                reason = event.get("reason", "") if status == "rejected" else ""
                if proposal.reject_reason != reason:
                    raise IntegrityError("rejection reason differs from audit")
                if event:
                    decided_times += int(proposal.decided_at != event["ts"])
            return len(self._decisions), staged_times, decided_times


def _load(path, name, data):
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    result = _parse_proposal_text(text, str(path), strict=True)
    if not result or result.id != name[:-len(PROPOSAL_SUFFIX)]:
        raise IntegrityError("proposal name and identifier disagree")
    return result


def _load_named(path):
    path = Path(path)
    if path.resolve(strict=True) != path:
        raise IntegrityError("redirected proposal path")
    with _stable_file(path) as (stream, info):
        data = stream.read()
        if len(data) != info.st_size:
            raise IntegrityError("incomplete proposal")
    return _load(path, path.name, data)


class ProposalInventory:
    """Reusable, deterministic scan of canonical proposal files.

    Every scan rereads every byte. Only closed entries can skip reparsing
    during a pending scan. An observed collection may grow, never shrink.
    Capture a new inventory for a deliberately replaced store.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._root = None
        self._names = frozenset()
        self._closed = {}

    def read(self, store: ReviewStore, status: str = "pending", *,
             workers: int = 1) -> List[Proposal]:
        if status not in (*PROPOSAL_STATUSES, "all"):
            raise ValueError("invalid proposal status")
        _workers(workers)
        root = Path(store.proposals_dir)
        with self._lock:
            if self._root is not None and self._root != root:
                raise IntegrityError("inventory belongs to a different review store")
            if root.resolve() != root:
                raise IntegrityError("redirected proposal directory")
            try:
                root.lstat()
            except FileNotFoundError:
                if self._root is not None or os.path.lexists(store.audit_path):
                    raise IntegrityError("missing proposal directory")
                return []
            before = _inventory(root, suffix=PROPOSAL_SUFFIX)
            if not self._names.issubset(before) or (not before and os.path.lexists(store.audit_path)):
                raise IntegrityError("proposal files disappeared")
            names = sorted(before, key=lambda name: name.name)

            def fetch(name):
                raw = _read_small(root, name, before[name])
                pin = hashlib.sha256(raw).digest()
                if status == "pending" and self._closed.get(name) == pin:
                    return name, pin, None
                return name, pin, _load(root / name, name.name, raw)

            closed = {}
            rows = []
            for name, pin, item in _ordered_map(names, fetch, workers, before):
                if item is None or item.status != "pending":
                    closed[name] = pin
                if item is not None and status in ("all", item.status):
                    rows.append(item)
            if before != _inventory(root, suffix=PROPOSAL_SUFFIX):
                raise IntegrityError("proposal directory changed")
            self._root = root
            self._names = frozenset(names)
            self._closed = closed
            return rows


@dataclass(frozen=True)
class ReviewCounts:
    proposals: int
    pending: int
    decisions: int
    audit_entries: int
    proposal_time_differences: int
    decision_time_differences: int


def verify_review(store: ReviewStore, *, workers: int = 1) -> ReviewCounts:
    """Check canonical membership and decision state, without repairing anything."""
    audit = (store._audit_index or AuditIndex(store.audit_path)).refresh()
    size = audit.size
    rows = ProposalInventory().read(store, "all", workers=workers)
    if audit.refresh().size != size:
        raise IntegrityError("audit advanced during proposal scan")
    decisions, staged, decided = audit._check_inventory(rows)
    return ReviewCounts(len(rows), len(rows) - decisions, decisions, audit.lines, staged, decided)


@dataclass(frozen=True)
class PendingBinding:
    """Expected evidence from an independent journal for one staged proposal."""
    proposal_id: str
    path: str
    source: str
    declaration: str
    client: str


def verify_pending(store: ReviewStore, bindings: Sequence[PendingBinding], *,
                   validate_line: Optional[Callable[[bytes], None]] = None) -> None:
    """Check an interrupted submission under the caller's transaction lock.

    Never stage/replay a proposal. A partial set, missing proposal event,
    in-progress approval, existing decision or changing log invalidates proof.
    """
    if not bindings:
        raise IntegrityError("empty submission")
    audit = AuditIndex(store.audit_path, require_existing=True, validate_line=validate_line).refresh()
    size = audit.size
    seen = set()
    root = Path(store.proposals_dir)
    if root.resolve(strict=True) != root:
        raise IntegrityError("redirected proposal directory")
    for binding in bindings:
        pid = binding.proposal_id
        if not pid or pid in seen or any(c in pid for c in "/\\:\0") or pid in (".", ".."):
            raise IntegrityError("ambiguous proposal identifier")
        seen.add(pid)
        name = pid + PROPOSAL_SUFFIX
        path = root / name
        if path != Path(binding.path) or path.resolve(strict=True) != path:
            raise IntegrityError("unexpected proposal path")
        row = _load_named(path)
        event = audit.first("propose", pid)
        if (row.status != "pending" or row._pending_approval is not None or not event
                or audit.decision(pid) is not None
                or row.source.strip() != binding.source.strip()
                or row.client != binding.client or event.get("client", "") != binding.client
                or event.get("declaration") != binding.declaration):
            raise IntegrityError("unverified pending proposal")
    if audit.refresh().size != size:
        raise IntegrityError("audit advanced during submission verification")
