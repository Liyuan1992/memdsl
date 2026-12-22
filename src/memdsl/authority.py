"""Minimal lifecycle-safe authority resolution for v0.6 read surfaces.

Phase 1 delegates lookup and structural safety to the internal
CompiledWorkspace.  A ``supersedes`` relation can affect serving only when its
source is active and uniquely identified, its target resolves uniquely and
exactly, and the edge does not participate in an active revision cycle.
Forks remain report-only and never select a winner.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

from memdsl.compiler import WorkspaceInput, ensure_compiled
from memdsl.model import Declaration, EXCLUDED_STATUSES


def resolve_unique_reference(
    workspace: WorkspaceInput,
    reference: str,
) -> Optional[Declaration]:
    """Resolve one full id or uniquely named bare reference.

    Full ids never fall back to their bare suffix.  Bare references resolve
    only when exactly one source declaration has that name.  Ambiguous,
    duplicate, empty, and wrongly prefixed references therefore have no
    authority effect in Phase 0A.
    """
    resolution = ensure_compiled(workspace).resolve_reference(reference)
    return resolution.declaration


def authoritative_superseded_ids(workspace: WorkspaceInput) -> Set[str]:
    """Return full ids excluded by authoritative ``supersedes`` relations."""
    compiled = ensure_compiled(workspace)
    return {
        edge.target_id
        for edge in compiled.authoritative_supersedes
        if edge.target_id is not None
    }


def _is_current(declaration: Declaration, status: str, superseded: Set[str]) -> bool:
    return status not in EXCLUDED_STATUSES and (
        not superseded or declaration.id not in superseded)


def current_declarations(workspace: WorkspaceInput) -> List[Declaration]:
    """Return the shared v0.6 service set after safe supersede exclusion.

    This is a narrow compatibility helper, not the proposed ResolvedView.
    ``Workspace.active()`` retains its historical serviceable/non-excluded
    meaning for callers that need the unprojected source set.
    """
    compiled = ensure_compiled(workspace)
    superseded = authoritative_superseded_ids(compiled)
    return [
        declaration for declaration in compiled.declarations
        if _is_current(declaration, declaration.status, superseded)
    ]


@dataclass(frozen=True)
class ClaimIndex:
    """Exact text matches for duplicate review, never an authorization decision."""
    matches: Mapping[str, Tuple[str, ...]]
    retired: FrozenSet[str]


def claim_index(workspace: WorkspaceInput, *, normalize: Callable[[str], str] = str,
                include_archived: bool = False) -> ClaimIndex:
    """Collect all equivalent claims without reviving a historical revision.

    A key that also names a withdrawn or superseded claim stays in retired,
    even if another declaration would otherwise be eligible. A caller can
    explicitly include archived text for duplicate inspection only.
    """
    compiled = ensure_compiled(workspace)
    prior = authoritative_superseded_ids(compiled)
    values = {}
    retired = set()
    ids = set()
    eligible = {"active", "archived"} if include_archived else {"active"}
    for decl in compiled.declarations:
        if not decl.id or decl.id in ids:
            raise ValueError("ambiguous declaration identifier")
        ids.add(decl.id)
        if not decl.claim_text:
            continue
        key = normalize(decl.claim_text)
        if not isinstance(key, str):
            raise TypeError("claim normalization must return a string")
        if decl.id in prior or decl.status in ("retracted", "superseded"):
            retired.add(key)
        elif decl.status in eligible:
            values.setdefault(key, []).append(decl.id)
    matches = {k: tuple(v) for k, v in values.items() if k not in retired}
    return ClaimIndex(MappingProxyType(matches), frozenset(retired))


@dataclass(frozen=True)
class ProjectionCoverage:
    """Independent membership sets for one rebuildable search projection."""
    current: FrozenSet[str]
    searchable: FrozenSet[str]
    ready: FrozenSet[str]
    missing: FrozenSet[str]
    extra: FrozenSet[str]
    noncurrent: FrozenSet[str]
    superseded: FrozenSet[str]

    @property
    def complete(self) -> bool:
        return not self.missing and not self.extra


def projection_coverage(workspace: WorkspaceInput, projected: Iterable[str], *,
                        invalid: Iterable[str] = ()) -> ProjectionCoverage:
    """Compare projection keys with current searchable source declarations.

    Provide invalid keys for content or provenance mismatches discovered by
    the index adapter. Membership alone cannot verify the projected content.
    """
    compiled = ensure_compiled(workspace)
    rows = current_declarations(compiled)
    current = frozenset(d.id for d in rows)
    if not all(current) or len(current) != len(rows):
        raise ValueError("ambiguous current declaration")
    searchable = frozenset(d.id for d in rows if d.has_capability("searchable") and d.claim_text)
    ids = tuple(projected)
    present = frozenset(ids)
    if len(present) != len(ids) or not all(isinstance(k, str) and k for k in present):
        raise ValueError("ambiguous projection")
    ready = (present & searchable) - set(invalid)
    return ProjectionCoverage(
        current, searchable, ready, searchable - ready, present - searchable,
        present - current, frozenset(authoritative_superseded_ids(compiled)))
