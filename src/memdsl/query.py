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
from collections import Counter
from difflib import SequenceMatcher
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from memdsl._wire import clip_text as _clip
from memdsl.authority import current_declarations
from memdsl.compiler import WorkspaceInput, ensure_compiled
from memdsl.lexical import query_terms
from memdsl.model import _declaration_fields, Declaration
from memdsl.view import ResolvedView, resolve_view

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
                if title == "MUST" and "exceptions" in declaration.fields:
                    detail = f" (exceptions: {declaration.fields['exceptions']})"
                elif title == "CONTEXT" and declaration.has_capability("temporal"):
                    if declaration.lifecycle.get("as_of"):
                        detail = f" (as_of {declaration.lifecycle['as_of']})"
                lines.append(f"- [{declaration.id}] {declaration.claim_text}"
                             f"{detail}{_render_lifecycle(declaration)}")
        if self.conflicts:
            lines.append("")
            lines.append("CONFLICT")
            for d, target in self.conflicts:
                lines.append(
                    f"- [{d.id}] conflicts_with [{target}]"
                    f"{_render_lifecycle(d)}")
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


def _active_alias_map(
    compiled,
    view: ResolvedView,
    enforced: bool,
) -> Dict[str, List[str]]:
    """Aliases trusted for query routing and MUST relevance.

    Candidate symbols remain visible in the memory map, but must not redirect
    a query or activate constraints before human confirmation. Keep this
    filter local so the older Workspace.alias_map() API retains its behavior.
    """
    amap: Dict[str, List[str]] = {}
    for alias, declarations in compiled.aliases.items():
        for decl in declarations:
            if view.lane_for(decl) != "authoritative" or decl.status != "active":
                continue
            amap.setdefault(alias, []).append(decl.name)
    dialect_aliases = (
        _dialect_aliases_for_view(compiled, view)
        if enforced and compiled.dialect_aliases else compiled.dialect_aliases
    )
    for phrase, targets in dialect_aliases.items():
        existing = set(amap.get(phrase, ()))
        if existing and existing != set(targets):
            continue
        amap.setdefault(phrase, []).extend(targets)
    return {phrase: sorted(set(symbols)) for phrase, symbols in amap.items()}


def build_evidence_pack(
    ws: WorkspaceInput,
    query: str,
    kinds: Optional[List[str]] = None,
    subject: Optional[str] = None,
    limit: int = 8,
    types: Optional[List[str]] = None,
) -> EvidencePack:
    """Run an indexed query and build a v0.6-compatible EvidencePack."""
    return _build_evidence_pack(
        resolve_view(ws),
        query,
        kinds=kinds,
        subject=subject,
        limit=limit,
        types=types,
    )


def build_resolved_evidence_pack(
    view: ResolvedView,
    query: str,
    kinds: Optional[List[str]] = None,
    subject: Optional[str] = None,
    limit: int = 8,
    types: Optional[List[str]] = None,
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
        enforced=True,
    )


def _build_evidence_pack_legacy(
    ws: WorkspaceInput,
    query: str,
    kinds: Optional[List[str]] = None,
    subject: Optional[str] = None,
    limit: int = 8,
    types: Optional[List[str]] = None,
) -> EvidencePack:
    """Phase 3 differential oracle using the pre-index full scoring scan."""
    return _build_evidence_pack(
        resolve_view(ws),
        query,
        kinds=kinds,
        subject=subject,
        limit=limit,
        types=types,
        candidate_mode="legacy",
    )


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
) -> EvidencePack:
    """Shared EvidencePack semantics over indexed or legacy candidates."""
    compiled = view.compiled
    if compiled is None:
        raise ValueError("ResolvedView is not bound to a compiled workspace")
    retrieval = view
    if view.enforcement_active and not enforced:
        # The public v1 Python executor uses legacy authority even for an
        # opted-in workspace. MCP/CLI route such workspaces to v2 instead.
        retrieval = resolve_view(compiled, replace(view.context, enforcement_mode="report"))
    pack = EvidencePack(
        query=query,
        schema_version=(
            RESOLVED_EVIDENCE_PACK_SCHEMA
            if enforced else EVIDENCE_PACK_SCHEMA),
        view=(view.envelope(include_diagnostics=False) if enforced else {}),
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
    amap = (retrieval._snapshot_aliases if retrieval._owned_snapshot and enforced == retrieval.enforcement_active
            else _active_alias_map(compiled, retrieval, enforced))
    lowered = query.lower()
    matched_aliases = {alias: list(symbols) for alias, symbols in amap.items() if alias in lowered}
    subject_hits = [symbol for symbols in matched_aliases.values() for symbol in symbols]
    if subject:
        subject_hits.append(subject)
    pack.resolved_subjects = sorted(set(subject_hits))

    type_filter = types if types is not None else kinds
    pool = retrieval._searchable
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
            compiled, retrieval, query_terms, subject_hits)
    )
    all_scored = (
        _score(
            d,
            query_terms,
            subject_hits,
            subject_routable=compiled.subject_is_routable(d),
            # Python callers can edit Declaration.fields after compilation.
            # Only a transport-owned view is isolated from such mutations.
            indexed_terms=matched_terms if retrieval._owned_snapshot else None,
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
    active_matches = sorted(
        (s for s in matched if s.declaration.status == "active"),
        key=_scored_sort_key,
    )
    provisional_matches = sorted(
        (s for s in matched if s.declaration.status != "active"),
        key=_scored_sort_key,
    )
    active_hits = active_matches[:result_limit]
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
    constraints = (
        retrieval._snapshot_constraints if retrieval._owned_snapshot
        else retrieval._live_constraints())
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
            len(active_matches) > result_limit
            or len(provisional_matches) > result_limit
            or len(excluded_matches) > 5
            or suggestions_truncated
        ),
    }
    if enforced:
        quarantined_matches = sorted(
            (
                _score(item, query_terms, [], subject_routable=False)
                for item in view.quarantined
                if item.has_capability("searchable")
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


def _dialect_aliases_for_view(compiled, view: ResolvedView) -> dict:
    """Keep Phase 4 dialect routing only when its source remains authoritative."""
    authoritative_symbols = {
        item.name for item in view.authoritative
        if item.runtime_role == "symbol" and item.status == "active"
    }
    mapping_sources = {}
    for declaration in view.authoritative:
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
) -> Iterable[Tuple[Declaration, Sequence[str]]]:
    postings = {term: compiled.lexical_terms[term] for term in dict.fromkeys(terms)
                if term in compiled.lexical_terms}
    if not subject_hits and len(postings) <= 1:
        for term, posting in postings.items():
            for item in posting:
                if view.lane_for(item) in {"authoritative", "provisional"}:
                    yield item, (term,)
        return
    selected: Dict[int, List[str]] = {}
    for term, posting in postings.items():
        for item in posting:
            matches = selected.setdefault(id(item), [])
            # In-memory callers can include the same declaration object twice.
            if not matches or matches[-1] != term:
                matches.append(term)
    for subject in dict.fromkeys(subject_hits):
        for declaration in compiled.by_subject.get(subject, ()):
            if (declaration.runtime_role != "symbol"
                    and declaration.has_capability("searchable")
                    and compiled.subject_is_routable(declaration)):
                selected.setdefault(id(declaration), [])
    for item in view._searchable:
        if id(item) in selected:
            yield item, selected[id(item)]


def _suggestion_vocabulary(view, include_restricted):
    vocabulary: Dict[Tuple[str, str], set] = {}
    active_symbols = set()
    for declaration in view.authoritative:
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
    for phrase, symbols in view.compiled.dialect_targets.items():
        vocabulary.setdefault((phrase, "dialect"), set()).update(symbols)
    return vocabulary, active_symbols


def _vocabulary_suggestions(
    compiled, view: ResolvedView, terms: Sequence[str], query: str, *,
    limit: int = 5, include_restricted: bool = False,
) -> Tuple[List[dict], List[str], bool]:
    """Suggest active public workspace vocabulary without changing routing."""
    if view._owned_snapshot and include_restricted == view.enforcement_active:
        vocabulary, active_symbols = view._snapshot_suggestion_vocabulary
    else:
        vocabulary, active_symbols = _suggestion_vocabulary(view, include_restricted)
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


def workspace_vocabulary(ws: WorkspaceInput, limit: int = 50) -> dict:
    """The words a workspace speaks: subjects, aliases, scopes, types, modules.

    A no-match answer is only useful if the agent learns which vocabulary to
    re-ask in; this is that vocabulary, computed from serviceable declarations.
    """
    active = current_declarations(ensure_compiled(ws))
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
    resolution = compiled.resolve_reference(decl_id)
    if resolution.status == "ambiguous":
        return f"declaration '{decl_id}' is ambiguous and cannot be resolved safely"
    d = resolution.declaration
    if d is None:
        return f"declaration '{decl_id}' not found"
    lines = [
        f"{d.id}",
        f"  file:    {d.file}:{d.line}",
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
    rels = d.relations()
    if rels:
        lines.append("  relations:")
        for rel, targets in rels.items():
            for t in targets:
                lines.append(f"    {rel} -> {t}")
    # reverse relations
    reverse = [
        f"    {edge.source_id} --{edge.relation}--> this"
        for edge in compiled.legacy_incoming(d)
    ]
    if reverse:
        lines.append("  referenced by:")
        lines.extend(reverse)
    ev = d.evidence
    if ev:
        lines.append("  evidence:")
        for k, v in ev.items():
            lines.append(f"    {k}: {v}")
    if d.access_policy:
        lines.append("  access policy:")
        for k, v in d.access_policy.items():
            lines.append(f"    {k}: {v}")
    return "\n".join(lines)
