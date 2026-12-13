"""Query executor: retrieve declarations and render a layered EvidencePack.

The reference executor uses a deterministic lexical inverted candidate index
plus alias resolution, with typed layering on top. It demonstrates the
*contract* (query in, MUST/SHOULD/CONTEXT/PROVISIONAL/CONFLICT/MISSING out) --
production systems should plug in a real retrieval backend (BM25,
embeddings, or both) behind the same contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from difflib import SequenceMatcher
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from memdsl._wire import clip_text as _clip
from memdsl.authority import current_declarations
from memdsl.compiler import WorkspaceInput, ensure_compiled, supersession_heads
from memdsl.compliance import applicable_constraints_from
from memdsl.lexical import query_terms
from memdsl.model import _declaration_fields, Declaration
from memdsl.view import ResolvedView, _expired, _readable, _validate_scope, resolve_view

EVIDENCE_PACK_SCHEMA = "memdsl.evidence_pack.v1"
RESOLVED_EVIDENCE_PACK_SCHEMA = "memdsl.evidence_pack.v2"

def _terms(text: str) -> List[str]:
    return query_terms(text)


@dataclass
class ScoredDeclaration:
    declaration: Declaration
    score: float
    matched_terms: List[str] = field(default_factory=list)


def _render_lifecycle(d: Declaration) -> str:
    """Make a declaration's authority level unambiguous in text output."""
    lifecycle = json.dumps(
        d.lifecycle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (
        f" [status={d.status}; runtime_role={d.runtime_role}; "
        f"lifecycle={lifecycle}]"
    )


@dataclass
class EvidencePack:
    query: str
    must: List[Declaration] = field(default_factory=list)
    should: List[Declaration] = field(default_factory=list)
    context: List[ScoredDeclaration] = field(default_factory=list)
    conflicts: List[Tuple[Declaration, str]] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    resolved_subjects: List[str] = field(default_factory=list)
    # Diagnostic retrieval trace (additive to memdsl.evidence_pack.v1): how
    # the query was interpreted and what the filters excluded, so an agent
    # that misses can correct course instead of concluding the memory is
    # absent.
    trace: Dict = field(default_factory=dict)
    # Additive to memdsl.evidence_pack.v1 and deliberately appended after the
    # original positional fields. Declarations that remain serviceable but
    # are not active (normally lifecycle.status=candidate) are visible here
    # without acquiring normative or factual authority.
    provisional: List[ScoredDeclaration] = field(default_factory=list)
    schema_version: str = EVIDENCE_PACK_SCHEMA
    status: str = "ok"
    view: Dict = field(default_factory=dict)
    quarantine: List[dict] = field(default_factory=list)
    review_hints: List[dict] = field(default_factory=list)

    # ---- rendering ----

    def render_text(self) -> str:
        lines: List[str] = []
        if self.resolved_subjects:
            lines.append(f"# resolved subjects: {', '.join(self.resolved_subjects)}")
        layers = (("MUST", self.must), ("SHOULD", self.should),
                  ("CONTEXT", self.context), ("PROVISIONAL", self.provisional))
        for title, items in layers:
            if title != "MUST":
                lines.append("")
            lines.append(title)
            if not items:
                lines.append("- (no constraints apply)" if title == "MUST" else "- (none)")
            for item in items:
                declaration = item.declaration if title in {"CONTEXT", "PROVISIONAL"} else item
                detail = ""
                if declaration.id == self.trace.get("via_revision"):
                    detail = " (current revision found through earlier wording)"
                if title == "MUST" and "exceptions" in declaration.fields:
                    detail = f" (exceptions: {declaration.fields['exceptions']})"
                elif title == "CONTEXT" and declaration.has_capability("temporal"):
                    if declaration.lifecycle.get("as_of"):
                        detail += f" (as_of {declaration.lifecycle['as_of']})"
                lines.append(f"- [{declaration.id}] {declaration.claim_text}"
                             f"{detail}{_render_lifecycle(declaration)}")
        if self.conflicts:
            lines.append("")
            lines.append("CONFLICT")
            for d, target in self.conflicts:
                lines.append(
                    f"- [{d.id}] conflicts_with [{target}]"
                    f"{_render_lifecycle(d)}")
        if self.review_hints:
            lines.extend(["", "REVIEW BEFORE USE"])
            for hint in self.review_hints:
                related = ", ".join(f"[{key}]" for key in hint["related_ids"])
                lines.append(f"- [{hint['id']}] {hint['code']} {related}")
        if self.missing:
            lines.append("")
            lines.append("MISSING")
            for m in self.missing:
                lines.append(f"- {m}")
        return "\n".join(lines)

    def as_dict(self) -> dict:
        """Plain-dict form of the pack: the stable contract for JSON and MCP.

        Declarations keep their type label and evidence so downstream
        consumers can tell a verified, evidence-backed item from a scored
        candidate instead of flattening both into one relevance list.
        """
        def decl(d: Declaration) -> dict:
            out = _declaration_fields(d, "id", "type", "kind", "runtime_role", "capabilities", "claim",
                                      "force", "scope", "subject", "confidence", "lifecycle",
                                      "access_policy", "status", "file", "line")
            if self.schema_version != EVIDENCE_PACK_SCHEMA:
                out.pop("access_policy", None)
                out["file"] = os.path.basename(d.file) if d.file else d.file
            if d.evidence:
                out["evidence"] = d.evidence
            return out

        def scored(hit: ScoredDeclaration) -> dict:
            return dict(decl(hit.declaration), score=round(hit.score, 3),
                        matched_terms=list(hit.matched_terms))

        payload = {
            "schema_version": self.schema_version,
            "query": self.query,
            "resolved_subjects": self.resolved_subjects,
            "must": [decl(d) for d in self.must],
            "should": [decl(d) for d in self.should],
            "context": [scored(hit) for hit in self.context],
            "provisional": [scored(hit) for hit in self.provisional],
            "conflicts": [{"id": d.id, "conflicts_with": t,
                           "runtime_role": d.runtime_role,
                           "status": d.status, "lifecycle": d.lifecycle}
                          for d, t in self.conflicts],
            "missing": self.missing,
            "search_trace": self.trace,
        }
        if self.review_hints:
            payload["review_hints"] = self.review_hints
        if self.schema_version != EVIDENCE_PACK_SCHEMA:
            payload.update({
                "status": self.status,
                "view": dict(self.view),
                "quarantine": list(self.quarantine),
            })
        return payload

    def render_json(self) -> str:
        return json.dumps(self.as_dict(), indent=2, ensure_ascii=False)


def _score(
    decl: Declaration,
    query_terms: List[str],
    subject_hits: List[str],
    *,
    subject_routable: bool = True,
    indexed_terms: Optional[Sequence[str]] = None,
) -> ScoredDeclaration:
    # Preserve query order while de-duplicating terms.  Iterating a set here
    # made the serialized matched_terms order depend on Python's hash seed.
    if indexed_terms is None:
        hay_terms = set(_terms(decl.searchable_text()))
        matched = [t for t in dict.fromkeys(query_terms) if t in hay_terms]
    else:
        matched = list(indexed_terms)
    score = float(len(matched))
    if subject_routable and decl.subject and decl.subject in subject_hits:
        score += 2.0
        matched.append(f"subject:{decl.subject}")
    if score > 0 and str(decl.confidence or "") == "high":
        score += 0.25
    return ScoredDeclaration(decl, score, matched)


def _scored_sort_key(scored: ScoredDeclaration) -> tuple:
    """Stable ranking key shared by active and provisional retrieval."""
    declaration = scored.declaration
    return (
        -scored.score,
        declaration.id,
        declaration.file,
        declaration.line,
    )


def _scope_vocabulary_source(
    view: ResolvedView, scope: str, *, constraints: Iterable[Declaration] = (),
) -> Tuple[Declaration, ...]:
    """Keep shared names referenced by visible local memory or unscoped rules."""
    local = tuple(
        d for d in view.compiled.by_scope.get(scope, ())
        if d.scope == scope and view.lane_for(d) == "authoritative"
        and _readable(d, view.context)
    )
    subjects = {d.subject for d in local if d.subject and view.compiled.subject_is_routable(d)}
    # A task with no local facts can still name the subject of a hard rule.
    # Only alias routing requests these extra names, never miss suggestions.
    subjects.update(
        d.subject for d in constraints if d.scope is None and d.subject
        and view.compiled.subject_is_routable(d) and _readable(d, view.context)
    )
    if not subjects:
        return local
    shared = (
        d for d in view.authoritative
        if d.scope in (None, "global") and d.scope != scope
        and ((d.runtime_role == "symbol" and d.name in subjects)
             or (d.has_capability("dialect_mapping") and isinstance(d.field("target"), str)
                 and d.field("target").strip() in subjects))
        and _readable(d, view.context)
    )
    return local + tuple(shared)


def _active_alias_map(
    compiled,
    view: ResolvedView,
    enforced: bool,
    source: Optional[Sequence[Declaration]] = None,
) -> Dict[str, List[str]]:
    """Aliases trusted for query routing and MUST relevance.

    Candidate symbols remain visible in the memory map, but must not redirect
    a query or activate constraints before human confirmation. Keep this
    filter local so the older Workspace.alias_map() API retains its behavior.
    """
    amap: Dict[str, List[str]] = {}
    visible = None if source is None else {id(d) for d in source}
    for alias, declarations in compiled.aliases.items():
        for decl in declarations:
            if visible is not None and id(decl) not in visible:
                continue
            if view.lane_for(decl) != "authoritative" or decl.status != "active":
                continue
            amap.setdefault(alias, []).append(decl.name)
    dialect_aliases = (
        _dialect_aliases_for_view(compiled, view, source)
        if (enforced or source is not None) and compiled.dialect_aliases else compiled.dialect_aliases
    )
    for phrase, targets in dialect_aliases.items():
        existing = set(amap.get(phrase, ()))
        if existing and existing != set(targets):
            continue
        amap.setdefault(phrase, []).extend(targets)
    return {phrase: sorted(set(symbols)) for phrase, symbols in amap.items()}


_WORD_SEPARATOR = re.compile(r"(?<=\w)[\s‐‑–—-]+(?=\w)")


def _ascii_word(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char == "_")


def _contains_alias(text: str, phrase: str) -> bool:
    # ASCII words need boundaries ("me" must not route "time"). CJK can
    # adjoin either end without a space, as it can in lexical.query_terms.
    start = text.find(phrase)
    while start >= 0:
        end = start + len(phrase)
        if ((not start or not _ascii_word(phrase[0]) or not _ascii_word(text[start - 1]))
                and (end == len(text) or not _ascii_word(phrase[-1]) or not _ascii_word(text[end]))):
            return True
        start = text.find(phrase, start + 1)
    return False


def _matched_aliases(amap, query: str) -> Dict[str, List[str]]:
    text = query.lower()
    normalized = _WORD_SEPARATOR.sub(" ", text)
    matches = {}
    variants = {}
    for phrase, symbols in amap.items():
        if not phrase.strip():
            continue
        direct = _contains_alias(text, phrase)
        if direct:
            matches[phrase] = list(symbols)
        # Allow AI-lab / AI lab / AI  lab without conflating two symbols
        # that deliberately use different spellings of the same phrase.
        if _WORD_SEPARATOR.search(phrase):
            key = _WORD_SEPARATOR.sub(" ", phrase)
            if _contains_alias(normalized, key):
                variants.setdefault(key, []).append((phrase, symbols))
    for group in variants.values():
        if not any(phrase in matches for phrase, _ in group) and len({tuple(s) for _, s in group}) == 1:
            matches.update((phrase, list(symbols)) for phrase, symbols in group)
    return matches


def build_evidence_pack(
    ws: WorkspaceInput,
    query: str,
    kinds: Optional[List[str]] = None,
    subject: Optional[str] = None,
    limit: int = 8,
    types: Optional[List[str]] = None,
    scope: Optional[str] = None,
) -> EvidencePack:
    """Query active and provisional memory, optionally in one exact scope.

    Scope narrows retrieval before ranking, never global or applicable rules.
    It is a task selector, not a substitute for access policy enforcement.
    Strict and quarantine workspaces return the enforced v2 contract.
    """
    return _build_evidence_pack(
        resolve_view(ws),
        query,
        kinds=kinds,
        subject=subject,
        limit=limit,
        types=types,
        scope=scope,
    )


def build_resolved_evidence_pack(
    view: ResolvedView,
    query: str,
    kinds: Optional[List[str]] = None,
    subject: Optional[str] = None,
    limit: int = 8,
    types: Optional[List[str]] = None,
    scope: Optional[str] = None,
) -> EvidencePack:
    """Build the Phase 5 EvidencePack v2 over an enforced ResolvedView."""
    if not isinstance(view, ResolvedView):
        raise TypeError("view must be a ResolvedView")
    return _build_evidence_pack(
        view,
        query,
        kinds=kinds,
        subject=subject,
        limit=limit,
        types=types,
        scope=scope,
        enforced=True,
    )


def _build_evidence_pack_legacy(
    ws: WorkspaceInput,
    query: str,
    kinds: Optional[List[str]] = None,
    subject: Optional[str] = None,
    limit: int = 8,
    types: Optional[List[str]] = None,
    scope: Optional[str] = None,
) -> EvidencePack:
    """Phase 3 differential oracle using the pre-index full scoring scan."""
    return _build_evidence_pack(
        resolve_view(ws),
        query,
        kinds=kinds,
        subject=subject,
        limit=limit,
        types=types,
        scope=scope,
        candidate_mode="legacy",
    )


def _revision_fallback(view, candidates, query_terms, scope):
    """Use earlier wording to locate a unique, readable current replacement.

    Only an uninterrupted linear chain is eligible. Never copy an old
    assertion, keyword or score into the new version, even in a trace.
    """
    compiled = view.compiled
    terms = set(query_terms)
    if len(terms) < 2 or not compiled.authoritative_supersedes:
        return None
    allowed = {item.id: item for item in candidates
               if item.runtime_role in {"assertion", "guidance"}
               and view.lane_for(item) == "authoritative"}
    if not allowed:
        return None
    found = set()
    # A predecessor with two direct successors cannot pick a winner.
    # Memoize the result for each linear suffix, including unavailable paths.
    successors = compiled._successors
    resolved = {}

    def usable(item):
        return (item is not None and item.scope == scope and item.status == "active"
                and _readable(item, view.context) and not _expired(item, view.context.as_of)
                and view.lane_for(item) in {"authoritative", "excluded"})

    for key in successors:
        prior = compiled.resolved_by_id[key]
        if (view.lane_for(prior) != "excluded" or not usable(prior)
                or prior.runtime_role not in {"assertion", "guidance"}
                or len(terms.intersection(_terms(prior.claim_text))) < 2):
            continue
        path = []
        while key not in resolved:
            path.append(key)
            choices = successors.get(key, ())
            if not choices:
                resolved[key] = key if key in allowed else None
                break
            if len(choices) != 1:
                resolved[key] = None
                break
            child = compiled.resolved_by_id[choices[0]]
            if (not usable(child) or child.kind != prior.kind or child.subject != prior.subject):
                resolved[key] = None
                break
            key = child.id
        for visited in path:
            resolved[visited] = resolved[key]
        if resolved[key] is not None:
            found.add(resolved[key])
            if len(found) > 1:
                return None
    return allowed[found.pop()] if found else None


def _build_evidence_pack(
    view: ResolvedView,
    query: str,
    *,
    kinds: Optional[List[str]],
    subject: Optional[str],
    limit: int,
    types: Optional[List[str]],
    candidate_mode: str = "indexed",
    enforced: bool = False,
    scope: Optional[str] = None,
) -> EvidencePack:
    """Shared EvidencePack semantics over indexed or legacy candidates."""
    _validate_scope(scope)
    compiled = view.compiled
    if compiled is None:
        raise ValueError("ResolvedView is not bound to a compiled workspace")
    # A workspace which opted into enforcement must never be silently
    # downgraded by a Python caller using the ordinary query entry point.
    enforced = enforced or view.enforcement_active
    pack = EvidencePack(
        query=query,
        schema_version=(
            RESOLVED_EVIDENCE_PACK_SCHEMA
            if enforced else EVIDENCE_PACK_SCHEMA),
        view=(view.envelope(include_diagnostics=False, include_quarantined=scope is None)
              if enforced else {}),
    )
    if enforced and view.blocked:
        pack.status = "compiler_error"
        pack.trace = {
            "view_id": view.view_id,
            "source_fingerprint": compiled.source_fingerprint,
            "indexes_used": [],
            "quarantined_matches": [],
            "truncated": False,
        }
        return pack
    query_terms = _terms(query)

    # alias resolution: map query words/phrases to canonical symbols
    constraints = (view._snapshot_constraints if view._owned_snapshot else tuple(view._live_constraints()))
    source = (_scope_vocabulary_source(view, scope, constraints=constraints)
              if scope is not None else None)
    amap = (view._snapshot_aliases if source is None and view._owned_snapshot
            and enforced == view.enforcement_active
            else _active_alias_map(compiled, view, enforced, source))
    matched_aliases = _matched_aliases(amap, query)
    subject_hits = [symbol for symbols in matched_aliases.values() for symbol in symbols]
    if subject:
        subject_hits.append(subject)
    pack.resolved_subjects = sorted(set(subject_hits))

    type_filter = types if types is not None else kinds
    # The scope boundary applies even to negative evidence (e.g. filter
    # diagnostics). A record in a different project is not a near miss.
    pool = view._searchable if scope is None else tuple(
        d for d in compiled.by_scope.get(scope, ())
        if d.scope == scope and d.runtime_role != "symbol" and d.has_capability("searchable")
        and view.lane_for(d) in {"authoritative", "provisional"}
        and _readable(d, view.context)
    )
    candidates = pool if type_filter is None and subject is None else [
        d for d in pool
        if (type_filter is None or d.kind in type_filter)
        and (
            subject is None
            or (
                d.subject == subject
                and compiled.subject_is_routable(d)
            )
        )
    ]

    score_pool = (
        ((d, None) for d in pool) if candidate_mode == "legacy"
        else _indexed_candidate_pool(
            compiled, view, query_terms, subject_hits, pool=pool if scope is not None else None)
    )
    all_scored = (
        _score(
            d,
            query_terms,
            subject_hits,
            subject_routable=compiled.subject_is_routable(d),
            # Python callers can edit Declaration.fields after compilation.
            # Only a transport-owned view is isolated from such mutations.
            indexed_terms=matched_terms if view._owned_snapshot else None,
        )
        for d, matched_terms in score_pool
    )
    all_positive = [item for item in all_scored if item.score > 0]
    candidate_objects = None if candidates is pool else {id(item) for item in candidates}
    matched = all_positive if candidate_objects is None else [
        item for item in all_positive if id(item.declaration) in candidate_objects
    ]

    # Authority lanes must be ranked and limited independently.  Otherwise a
    # high-scoring candidate can consume the shared result budget, displacing
    # an active hit and indirectly changing MUST/SHOULD/CONTEXT/CONFLICT.
    # Provisional memory remains bounded, but never competes with active
    # authority for its result slots.
    result_limit = max(0, limit)
    via_revision = None
    if (scope is not None and result_limit
            and not any(s.declaration.status == "active" and s.declaration.runtime_role != "constraint"
                        for s in matched)):
        via_revision = _revision_fallback(view, candidates, query_terms, scope)
        if via_revision is not None:
            matched.append(ScoredDeclaration(via_revision, 0.0, []))
            if matched is not all_positive:
                all_positive.append(matched[-1])
    active_matches = sorted(
        (s for s in matched if s.declaration.status == "active"),
        key=_scored_sort_key,
    )
    provisional_matches = sorted(
        (s for s in matched if s.declaration.status != "active"),
        key=_scored_sort_key,
    )
    # Scoped hard rules already have an independent, unbounded MUST lane.
    # Do not let them crowd out the requested local assertions or guidance.
    if scope is None:
        active_hits = active_matches[:result_limit]
        active_truncated = len(active_matches) > result_limit
    else:
        ordinary = [s for s in active_matches if s.declaration.runtime_role != "constraint"]
        active_hits = [s for s in active_matches if s.declaration.runtime_role == "constraint"]
        active_hits.extend(ordinary[:result_limit])
        active_hits.sort(key=_scored_sort_key)
        active_truncated = len(ordinary) > result_limit
    provisional_hits = provisional_matches[:result_limit]
    pack.provisional.extend(provisional_hits)
    # MISSING is an authoritative lane too.  Provisional matches may be shown
    # as leads, but they cannot suppress an active-memory gap.
    has_active_hits = bool(active_hits)

    # Filters must fail loud: score what they excluded so a miss can say
    # "the memory exists, your filter hid it" instead of a silent no-match.
    excluded_matches: List[ScoredDeclaration] = []
    if len(candidates) != len(pool):
        excluded_matches = sorted(
            [item for item in all_positive
             if id(item.declaration) not in candidate_objects],
            key=_scored_sort_key)
    # Provisional matches are informative only: they must not fan out through
    # a shared subject or scope and thereby activate an authoritative MUST.
    hit_ids = {s.declaration.id for s in active_hits}
    hit_subjects = {
        s.declaration.subject
        for s in active_hits
        if s.declaration.subject
        if compiled.subject_is_routable(s.declaration)
    }
    hit_scopes = {
        s.declaration.scope for s in active_hits if s.declaration.scope}

    # MUST: constraints that matched, share subject/scope with hits, or are
    # global. Domain types reach this layer through runtime_role.
    if scope is not None:
        # A candidate must not activate a rule. Use all matching active
        # subjects before ordinary filters and limits, plus explicit routing.
        hit_subjects.update(subject_hits)
        hit_subjects.update(
            s.declaration.subject for s in all_positive
            if s.declaration.status == "active" and s.declaration.subject
            and compiled.subject_is_routable(s.declaration)
        )
        unscoped = []
        for d in constraints:
            if not _readable(d, view.context):
                continue
            if d.scope in ("global", scope):
                pack.must.append(d)
            elif d.scope is None:
                if d.subject in hit_subjects and compiled.subject_is_routable(d):
                    pack.must.append(d)
                else:
                    unscoped.append(d)
        pack.must.extend(applicable_constraints_from(unscoped, query))
        pack.must.sort(key=lambda d: d.id)
    else:
        for d in constraints:
            relevant = (
                d.id in hit_ids
                or d.scope in hit_scopes
                or (
                    compiled.subject_is_routable(d)
                    and d.subject in hit_subjects
                )
                or d.scope == "global"
            )
            if relevant:
                pack.must.append(d)

    must_ids = {d.id for d in pack.must}

    pack.should = [
        s.declaration for s in active_hits
        if s.declaration.runtime_role == "guidance" and s.declaration.id not in must_ids
    ]
    normative_ids = must_ids.union(d.id for d in pack.should)
    pack.context = [
        s for s in active_hits
        if s.declaration.runtime_role == "assertion" and s.declaration.id not in normative_ids
    ]

    # CONFLICT: declared conflicts among selected declarations
    selected = pack.must + pack.should + [s.declaration for s in pack.context]
    selected_ids = {d.id for d in selected}
    for d in selected:
        if compiled.resolved_by_id.get(d.id) is not d:
            continue
        conflicts = (
            edge for edge in compiled.outgoing.get(d.id, ())
            if edge.relation == "conflicts_with" and edge.target_id in selected_ids
        )
        for edge in sorted(conflicts, key=lambda edge: edge.ordinal):
            pack.conflicts.append((d, edge.target_ref))
    pack.review_hints = _review_hints(view, selected_ids)

    # MISSING: explicit gaps
    if not has_active_hits:
        pack.missing.append(
            f"no active declarations matched query terms: {query_terms}")
    excluded_active_matches = [
        item for item in excluded_matches
        if item.declaration.status == "active"
    ]
    if excluded_active_matches and not has_active_hits:
        pack.missing.append(
            f"{len(excluded_active_matches)} active declaration(s) matched "
            "the query but "
            "were excluded by type/subject filters")
    if subject and not any(d.subject == subject for d in selected):
        pack.missing.append(
            f"no active declarations found for subject '{subject}'")
    for s in matched:
        if s.declaration.status == "active" and s.declaration.runtime_role == "question":
            d = s.declaration
            pack.missing.append(
                f"question [{d.id}]: {d.claim_text}{_render_lifecycle(d)}")

    if has_active_hits:
        vocabulary_suggestions = []
        retry_queries = []
        suggestions_truncated = False
    else:
        vocabulary_suggestions, retry_queries, suggestions_truncated = (
            _vocabulary_suggestions(
                compiled,
                view,
                query_terms,
                query,
                include_restricted=enforced,
                source=_scope_vocabulary_source(view, scope) if scope is not None else None,
            )
        )
    dialect_candidate = _dialect_candidate(
        compiled, vocabulary_suggestions) if not has_active_hits else None
    indexes_used = [
        "legacy_scan" if candidate_mode == "legacy" else "lexical_terms",
        "active_aliases",
    ]
    if subject_hits:
        indexes_used.append("subject")
    if type_filter is not None:
        indexes_used.append("type_filter")
    if subject is not None:
        indexes_used.append("subject_filter")
    pack.trace = {
        "view_id": view.view_id,
        "source_fingerprint": compiled.source_fingerprint,
        "indexes_used": indexes_used,
        "query_terms": query_terms,
        "matched_aliases": matched_aliases,
        "filters": {
            "types": list(type_filter) if type_filter is not None else None,
            "subject": subject,
        },
        "candidate_pool_total": len(all_positive),
        "candidate_pool_after_filters": len(matched),
        "candidates_considered": len(candidates),
        "hits": len(active_hits) + len(provisional_hits),
        "excluded_by_filters_total": len(excluded_matches),
        "excluded_by_filters": [
            {"id": s.declaration.id,
             "type": s.declaration.kind,
             "subject": s.declaration.subject,
             "matched_terms": sorted(s.matched_terms)}
            for s in excluded_matches[:5]
        ],
        "quarantined_matches": [],
        "vocabulary_suggestions": vocabulary_suggestions,
        "retry_queries": retry_queries,
        "truncated": bool(
            active_truncated
            or len(provisional_matches) > result_limit
            or len(excluded_matches) > 5
            or suggestions_truncated
        ),
    }
    if scope is not None:
        pack.trace["filters"]["scope"] = scope
        indexes_used.append("scope_filter")
    if via_revision is not None:
        pack.trace["via_revision"] = via_revision.id
        indexes_used.append("supersedes")
    if enforced:
        quarantined_matches = sorted(
            (
                _score(item, query_terms, [], subject_routable=False)
                for item in view.quarantined
                if item.has_capability("searchable")
                and (scope is None or (item.scope == scope and _readable(item, view.context)))
            ),
            key=_scored_sort_key,
        )
        quarantined_matches = [
            item for item in quarantined_matches if item.score > 0]
        pack.quarantine = [
            {
                "id": item.declaration.id,
                "reasons": list(view.reasons_for(item.declaration)),
                "matched_terms": list(item.matched_terms),
            }
            for item in quarantined_matches[:5]
        ]
        pack.trace["quarantined_matches"] = list(pack.quarantine)
        strongest_quarantine = (
            quarantined_matches[0].score if quarantined_matches else 0.0)
        strongest_active = active_hits[0].score if active_hits else 0.0
        if quarantined_matches and strongest_quarantine >= strongest_active:
            pack.status = "quarantined"
        elif active_hits:
            pack.status = "ok"
        elif provisional_hits:
            pack.status = "provisional_only"
        else:
            pack.status = "no_match"
        pack.trace["truncated"] = bool(
            pack.trace["truncated"] or len(quarantined_matches) > 5)
    if dialect_candidate is not None:
        pack.trace["dialect_candidate"] = dialect_candidate

    return pack


def _review_hints(view: ResolvedView, selected_ids: set) -> List[dict]:
    """Expose related risks without adding hits or granting any authority.

    Even in report mode these new hints do not discover restricted records.
    A conflict can be declared in either direction. CONFLICT itself retains
    the historical two-selected-endpoints contract and original references.
    """
    compiled = view.compiled
    hints = {}

    def readable(key):
        item = compiled.resolved_by_id.get(key)
        return item is not None and _readable(item, view.context)

    def current(key):
        return readable(key) and view.lane_for(compiled.resolved_by_id[key]) == "authoritative"

    def add(code, key, other):
        hints.setdefault((code, key), set()).add(other)

    has_revision = False
    for key in selected_ids:
        if not current(key):
            continue
        for dep in view.inactive_dependencies(key):
            add("inactive_dependency", key, dep)
        for edge in compiled.outgoing.get(key, ()):
            if edge.status != "resolved":
                continue
            other = edge.target_id
            if edge.relation == "conflicts_with" and other not in selected_ids and current(other):
                add("conflict_outside_selection", key, other)
            elif edge.relation == "supersedes":
                has_revision = True
        for edge in compiled.incoming.get(key, ()):
            if (edge.relation == "conflicts_with" and edge.source_id not in selected_ids
                    and current(edge.source_id)):
                add("conflict_outside_selection", key, edge.source_id)

    if has_revision:
        # Follow readable paths through historical versions. Intermediates
        # may themselves have been superseded, while both tips must be live.
        def follow(key):
            item = compiled.resolved_by_id[key]
            return (readable(key) and item.status == "active"
                    and view.lane_for(item) != "quarantined"
                    and "expired" not in view.reasons_for(item))

        forks = {d.related_ids[0] for d in view.diagnostics
                 if d.code == "supersedes_fork" and d.related_ids}
        for base in forks:
            if not follow(base):
                continue
            heads = {key for key in supersession_heads(compiled, base, can_follow=follow)
                     if current(key)}
            if len(heads) > 1 and heads.intersection(selected_ids):
                hints["supersedes_fork", base] = heads
    return [{"code": code, "id": key, "related_ids": sorted(related)}
            for (code, key), related in sorted(hints.items())]


def _dialect_aliases_for_view(compiled, view: ResolvedView, source=None) -> dict:
    """Keep Phase 4 dialect routing only when its source remains authoritative."""
    source = view.authoritative if source is None else source
    authoritative_symbols = {
        item.name for item in source
        if item.runtime_role == "symbol" and item.status == "active"
    }
    mapping_sources = {}
    for declaration in source:
        if not declaration.has_capability("dialect_mapping"):
            continue
        phrases = declaration.field("phrases")
        target = declaration.field("target")
        if not isinstance(phrases, list) or not isinstance(target, str):
            continue
        for phrase in phrases:
            mapping_sources.setdefault(str(phrase).strip().lower(), set()).add(target)
    allowed = {}
    for phrase, targets in compiled.dialect_aliases.items():
        visible = authoritative_symbols.intersection(mapping_sources.get(phrase, ()))
        matches = tuple(target for target in targets if target in visible)
        if matches:
            allowed[phrase] = matches
    return allowed


def _indexed_candidate_pool(
    compiled,
    view: ResolvedView,
    terms: Sequence[str],
    subject_hits: Sequence[str],
    *,
    pool: Optional[Sequence[Declaration]] = None,
) -> Iterable[Tuple[Declaration, Sequence[str]]]:
    postings = {term: compiled.lexical_terms[term] for term in dict.fromkeys(terms)
                if term in compiled.lexical_terms}
    allowed = None if pool is None else {id(d) for d in pool}
    if not subject_hits and len(postings) <= 1:
        for term, posting in postings.items():
            for item in posting:
                if ((allowed is None and view.lane_for(item) in {"authoritative", "provisional"})
                        or (allowed is not None and id(item) in allowed)):
                    yield item, (term,)
        return
    selected: Dict[int, List[str]] = {}
    for term, posting in postings.items():
        for item in posting:
            if allowed is not None and id(item) not in allowed:
                continue
            matches = selected.setdefault(id(item), [])
            # In-memory callers can include the same declaration object twice.
            if not matches or matches[-1] != term:
                matches.append(term)
    for subject in dict.fromkeys(subject_hits):
        for declaration in compiled.by_subject.get(subject, ()):
            if allowed is not None and id(declaration) not in allowed:
                continue
            if (declaration.runtime_role != "symbol"
                    and declaration.has_capability("searchable")
                    and compiled.subject_is_routable(declaration)):
                selected.setdefault(id(declaration), [])
    for item in (view._searchable if pool is None else pool):
        if id(item) in selected:
            yield item, selected[id(item)]


def _suggestion_vocabulary(view, include_restricted, source=None):
    vocabulary: Dict[Tuple[str, str], set] = {}
    active_symbols = set()
    for declaration in (view.authoritative if source is None else source):
        if not include_restricted and declaration.access_policy:
            continue
        if declaration.module:
            vocabulary.setdefault((declaration.module.lower(), "module"), set())
        vocabulary.setdefault((declaration.kind.lower(), "type"), set())
        if declaration.runtime_role != "symbol":
            continue
        symbol = declaration.name
        active_symbols.add(symbol)
        phrases = [(symbol.rsplit(".", 1)[-1].lower(), "symbol")]
        canonical = declaration.fields.get("canonical_name")
        if isinstance(canonical, str) and canonical.strip():
            phrases.append((canonical.strip().lower(), "canonical_name"))
        aliases = declaration.fields.get("aliases")
        if isinstance(aliases, list):
            phrases.extend((str(alias).strip().lower(), "alias")
                           for alias in aliases if str(alias).strip())
        for phrase, category in phrases:
            vocabulary.setdefault((phrase, category), set()).add(symbol)
    dialect = (view.compiled.dialect_targets if source is None and not view.enforcement_active
               else _dialect_aliases_for_view(view.compiled, view, source))
    for phrase, symbols in dialect.items():
        vocabulary.setdefault((phrase, "dialect"), set()).update(symbols)
    return vocabulary, active_symbols


def _vocabulary_suggestions(
    compiled, view: ResolvedView, terms: Sequence[str], query: str, *,
    limit: int = 5, include_restricted: bool = False,
    source: Optional[Sequence[Declaration]] = None,
) -> Tuple[List[dict], List[str], bool]:
    """Suggest active public workspace vocabulary without changing routing."""
    if source is None and view._owned_snapshot and include_restricted == view.enforcement_active:
        vocabulary, active_symbols = view._snapshot_suggestion_vocabulary
    else:
        vocabulary, active_symbols = _suggestion_vocabulary(view, include_restricted, source)
    priority = {"symbol": 0, "alias": 1, "canonical_name": 2, "dialect": 3, "module": 4, "type": 5}
    ranked = []
    qualifying = 0
    for query_term in dict.fromkeys(terms):
        counts = Counter(query_term)
        best = None
        for phrase, category in vocabulary:
            if query_term == phrase or not phrase:
                continue
            score, reason = _suggestion_score(query_term, phrase, counts)
            if score < 0.72:
                continue
            qualifying += 1
            row = (-score, query_term, phrase, priority[category], category, reason)
            if best is None or row < best:
                best = row
        if best is not None:
            ranked.append(best)

    suggestions = []
    for _, query_term, phrase, _, category, reason in sorted(ranked):
        symbols = sorted(vocabulary[phrase, category] & active_symbols)
        suggestions.append({
            "query_term": query_term,
            "suggestion": phrase,
            "category": category,
            "reason": reason,
            "authoritative": True,
            "ambiguous": len(symbols) > 1,
            "symbols": symbols,
        })
        if len(suggestions) >= limit:
            break

    retry_queries = []
    replacements = {
        item["query_term"]: item["suggestion"]
        for item in suggestions
        if not item["ambiguous"]
    }
    for term, replacement in replacements.items():
        retry = " ".join(
            replacement if item == term else item for item in terms)
        if retry and retry.lower() != str(query or "").strip().lower():
            retry_queries.append(retry)
    retry_queries = list(dict.fromkeys(retry_queries))[:limit]
    return suggestions, retry_queries, qualifying > len(suggestions)


def _dialect_candidate(compiled, suggestions: Sequence[dict]) -> Optional[dict]:
    """Return an advisory, non-writing proposal template for one safe retry."""
    if len(compiled.dialect_mapping_types) != 1:
        return None
    suggestion = next((
        item for item in suggestions
        if not item.get("ambiguous") and len(item.get("symbols", ())) == 1
    ), None)
    if suggestion is None:
        return None
    phrase = str(suggestion["query_term"])
    target = str(suggestion["symbols"][0])
    slug = "_".join(query_terms(phrase)) or "phrase"
    digest = hashlib.sha256(
        f"{phrase}\0{target}".encode("utf-8")).hexdigest()[:10]
    return {
        "status": "proposal_required",
        "mapping_type": compiled.dialect_mapping_types[0],
        "phrase": phrase,
        "target": target,
        "name_hint": f"dialect.{slug}.{digest}",
        "fields": {
            "target": target,
            "phrases": [phrase],
            "polarity": "positive",
            "lifecycle": {"status": "active"},
        },
        "requires_evidence": True,
        "requires_review": True,
        "boundary": (
            "This is an advisory template only. The query did not write Source; "
            "a host must add trusted evidence and submit it through the existing "
            "proposal/review/approval lane. Pending mappings never route."
        ),
    }


def _suggestion_score(query_term: str, phrase: str, counts=None) -> Tuple[float, str]:
    if (len(query_term) >= 3 and len(phrase) >= 3
            and (query_term.startswith(phrase) or phrase.startswith(query_term))):
        return 0.95, "prefix"
    if counts is not None:
        # Matching blocks consume disjoint occurrences in each string. Neither
        # the shorter length nor the shared character count can understate them.
        total = len(query_term) + len(phrase)
        if total and (2.0 * min(len(query_term), len(phrase)) / total < 0.72 or
                      2.0 * sum(min(n, phrase.count(char)) for char, n in counts.items()) / total < 0.72):
            return 0.0, "edit_distance"
    return SequenceMatcher(None, query_term, phrase).ratio(), "edit_distance"


def workspace_vocabulary(ws: WorkspaceInput, limit: int = 50, *, scope: Optional[str] = None) -> dict:
    """The words a workspace speaks: subjects, aliases, scopes, types, modules.

    A no-match answer is only useful if the agent learns which vocabulary to
    re-ask in; this is that vocabulary, computed from serviceable declarations.
    """
    _validate_scope(scope)
    compiled = ensure_compiled(ws)
    if scope is not None:
        active = _scope_vocabulary_source(resolve_view(compiled), scope)
    elif compiled.enforcement_mode in {"strict", "quarantine"}:
        active = resolve_view(compiled).authoritative
    else:
        active = current_declarations(compiled)
    subjects = []
    for d in active:
        if d.runtime_role != "symbol":
            continue
        entry: dict = {"symbol": d.name}
        canonical = d.fields.get("canonical_name")
        if isinstance(canonical, str) and canonical:
            entry["canonical_name"] = canonical
        aliases = d.fields.get("aliases")
        if isinstance(aliases, list) and aliases:
            entry["aliases"] = [str(a) for a in aliases]
        subjects.append(entry)
    types: Dict[str, int] = {}
    for d in active:
        types[d.kind] = types.get(d.kind, 0) + 1
    scopes = sorted({d.scope for d in active if d.scope})
    modules = sorted({d.module for d in active if d.module})
    result = {
        "subjects": subjects[:limit],
        "scopes": scopes[:limit],
        "modules": modules[:limit],
        "types": dict(sorted(types.items())),
    }
    # Preserve ordinary v1 payload snapshots while making every actual
    # truncation visible.  Catalog v1 always carries total/truncated fields;
    # this additive v1 compatibility path emits them only when the old 50-item
    # slice would otherwise hide vocabulary.
    for name, values in (
        ("subjects", subjects),
        ("scopes", scopes),
        ("modules", modules),
    ):
        if len(values) > limit:
            result[f"{name}_total"] = len(values)
            result[f"{name}_truncated"] = True
    return result


def build_memory_map(ws: WorkspaceInput, claim_chars: int = 120) -> dict:
    """Compact per-module index of every serviceable declaration.

    Designed to sit in an agent's context from turn one -- the agent knows
    what memory exists before it queries, instead of discovering the
    workspace only through retrieval misses. Candidate status is explicit so
    provisional memory cannot masquerade as active authority. Claims are
    truncated and carry no evidence: the map is for navigation, not citation.
    """
    compiled = ensure_compiled(ws)
    if compiled.enforcement_mode in {"strict", "quarantine"}:
        # The flat map has no authority lanes. Match the enforced CLI/MCP
        # contract and direct callers to the permission-aware catalog.
        return {
            "schema_version": "memdsl.map.v2",
            "status": "unsupported_view",
            "declarations": 0,
            "modules": [],
            "vocabulary": {},
            "next_actions": ["Use build_memory_catalog for an enforced workspace."],
        }
    modules: Dict[str, List[dict]] = {}
    total = 0
    for d in current_declarations(compiled):
        entry: dict = {"id": d.id, "type": d.kind,
                       "runtime_role": d.runtime_role,
                       "status": d.status,
                       "lifecycle": d.lifecycle}
        if d.subject:
            entry["subject"] = d.subject
        if d.scope:
            entry["scope"] = d.scope
        if d.runtime_role == "symbol":
            parts = []
            canonical = d.fields.get("canonical_name")
            if isinstance(canonical, str) and canonical:
                parts.append(f'"{canonical}"')
            aliases = d.fields.get("aliases")
            if isinstance(aliases, list) and aliases:
                parts.append("aliases: " + ", ".join(str(a) for a in aliases))
            entry["summary"] = "; ".join(parts)
        else:
            entry["summary"] = _clip(d.claim_text, claim_chars)
        modules.setdefault(d.module or "", []).append(entry)
        total += 1
    return {
        "declarations": total,
        "modules": [
            {"module": name or "(none)", "declarations": len(items),
             "items": items}
            for name, items in sorted(modules.items())
        ],
        "vocabulary": workspace_vocabulary(compiled),
    }


def render_memory_map_text(map_data: dict) -> str:
    """Render a memory map as a compact text index for context residence."""
    if map_data.get("status") == "unsupported_view":
        return "unsupported_view: " + " ".join(map_data["next_actions"])
    lines = [
        f"# memory map: {map_data['declarations']} declaration(s) "
        f"in {len(map_data['modules'])} module(s)"
    ]
    for mod in map_data["modules"]:
        lines.append("")
        lines.append(f"## module {mod['module']}")
        for item in mod["items"]:
            status = item.get("status", "active")
            lifecycle = item.get("lifecycle", {"status": status})
            lifecycle_text = json.dumps(
                lifecycle, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"))
            head = (
                f"- [{item['id']}] {item['runtime_role']} "
                f"[status={status}; lifecycle={lifecycle_text}]"
            )
            details = []
            if item.get("subject"):
                details.append(f"subject {item['subject']}")
            if item.get("scope"):
                details.append(f"scope {item['scope']}")
            if details:
                head += " (" + ", ".join(details) + ")"
            if item.get("summary"):
                head += f": {item['summary']}"
            lines.append(head)
    vocab = map_data.get("vocabulary", {})
    if vocab:
        lines.append("")
        lines.append("## vocabulary")
        subject_bits = []
        for s in vocab.get("subjects", []):
            bit = s["symbol"]
            names = [s.get("canonical_name", "")] + list(s.get("aliases", []))
            names = [n for n in dict.fromkeys(names) if n]
            if names:
                bit += " (aka " + ", ".join(names) + ")"
            subject_bits.append(bit)
        if subject_bits:
            lines.append("subjects: " + "; ".join(subject_bits))
        if vocab.get("scopes"):
            lines.append("scopes: " + ", ".join(vocab["scopes"]))
        if vocab.get("types"):
            lines.append("types: " + ", ".join(
                f"{name}({count})" for name, count in vocab["types"].items()))
    return "\n".join(lines)




def explain(ws: WorkspaceInput, decl_id: str) -> str:
    """Render one declaration with its relations and evidence."""
    compiled = ensure_compiled(ws)
    view = resolve_view(compiled) if compiled.enforcement_mode in {"strict", "quarantine"} else None
    if view is not None and view.blocked:
        return "compiler_error: repair blocking diagnostics before reading declarations"
    resolution = compiled.resolve_reference(decl_id)
    if resolution.status == "ambiguous":
        return f"declaration '{decl_id}' is ambiguous and cannot be resolved safely"
    d = resolution.declaration
    if d is None:
        return f"declaration '{decl_id}' not found"
    if view is not None:
        if not _readable(d, view.context):
            return "unauthorized"
        lane = view.lane_for(d)
        if lane not in {"authoritative", "provisional"}:
            return f"declaration '{decl_id}' is {lane}"
    lines = [
        f"{d.id}",
        f"  file:    {os.path.basename(d.file) if view is not None else d.file}:{d.line}",
        f"  module:  {d.module or '(none)'}",
        f"  type:    {d.kind}",
        f"  role:    {d.runtime_role}",
        f"  status:  {d.status}",
    ]
    if d.subject:
        lines.append(f"  subject: {d.subject}")
    if d.force:
        lines.append(f"  force:   {d.force}")
    if d.scope:
        lines.append(f"  scope:   {d.scope}")
    if d.confidence is not None:
        lines.append(f"  confidence: {d.confidence}")
    if d.claim_text:
        lines.append(f"  claim:   {d.claim_text}")
    if view is None:
        rels = d.relations()
        incoming = compiled.legacy_incoming(d)
    else:
        # Filter in both directions. Even a readable record can refer to a
        # private, expired or quarantined target through its raw fields.
        visible = {item.id for item in view.authoritative + view.provisional}
        rels = {}
        for edge in compiled.outgoing.get(d.id, ()):
            if edge.status == "resolved" and edge.target_id in visible:
                rels.setdefault(edge.relation, []).append(edge.target_ref)
        incoming = [edge for edge in compiled.incoming.get(d.id, ())
                    if edge.status == "resolved" and edge.source_id in visible]
    if rels:
        lines.append("  relations:")
        for rel, targets in rels.items():
            for t in targets:
                lines.append(f"    {rel} -> {t}")
    # reverse relations
    reverse = [
        f"    {edge.source_id} --{edge.relation}--> this"
        for edge in incoming
    ]
    if reverse:
        lines.append("  referenced by:")
        lines.extend(reverse)
    ev = d.evidence
    if ev:
        lines.append("  evidence:")
        for k, v in ev.items():
            lines.append(f"    {k}: {v}")
    if view is None and d.access_policy:
        lines.append("  access policy:")
        for k, v in d.access_policy.items():
            lines.append(f"    {k}: {v}")
    return "\n".join(lines)
