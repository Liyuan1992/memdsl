"""Optional lexical candidates from one host-supplied, authorized read snapshot."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import log1p
import re
import unicodedata
from weakref import ref

from memdsl.view import ResolvedView, _readable


_WEIGHTS = {"word": 1.0, "unigram": 0.15, "bigram": 0.7, "trigram": 1.0}
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_CJK = r"\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af"
_RUN = re.compile(f"([{_CJK}]+)|[^{_CJK}]+")
_WORD = re.compile(r"[^\W_]+")


def _terms(text):
    normalized = _CAMEL.sub(" ", unicodedata.normalize("NFKC", text)).casefold()
    for match in _RUN.finditer(normalized):
        run = match[0]
        if match.lastindex is None:
            for word in _WORD.finditer(run):
                yield "word", word[0]
        elif len(run) == 1:
            yield "unigram", run
        else:
            for width, kind in ((2, "bigram"), (3, "trigram")):
                for i in range(len(run) - width + 1):
                    yield kind, run[i:i + width]


def _count_fields(*values):
    text = "\n".join(v for v in values if isinstance(v, str) and v)
    return Counter(_terms(text))


def _eligible(view, declaration):
    return (declaration.status == "active" and _readable(declaration, view.context)
            and view.compiled.resolved_by_id.get(declaration.id) is declaration)


class CandidateIndex:
    """Suggest records by ID and score on a fixed read view.

    Pass the same live ResolvedView object to each call. Rebuild from a fresh
    view after source edits, schema or policy changes, or a change of reader,
    roles or as-of date. A retained snapshot cannot discover external changes.
    Suggestions have no effect on rule execution, approval or the default query.
    """

    def __init__(self, view: ResolvedView, *, candidate_ids=None):
        if not isinstance(view, ResolvedView) or view.compiled is None or view.blocked:
            raise ValueError("An unblocked, workspace-bound view is required.")
        if isinstance(candidate_ids, (str, bytes)):
            raise TypeError("candidate_ids must be an iterable of declaration IDs")
        allowed = None if candidate_ids is None else frozenset(candidate_ids)
        if allowed is not None and not all(isinstance(key, str) and key and key == key.strip() for key in allowed):
            raise ValueError("candidate_ids must contain exact nonempty declaration IDs")
        self._view = ref(view)
        self._view_id = view.view_id
        self._ids_by_role = defaultdict(set)
        documents = []
        df = Counter()
        body_total = meta_total = 0
        for decl in view.authoritative:
            if (allowed is not None and decl.id not in allowed) or not _eligible(view, decl):
                continue
            self._ids_by_role[decl.runtime_role].add(decl.id)
            body = _count_fields(decl.fields.get("title"), decl.name, decl.claim_text)
            meta = _count_fields(decl.scope, decl.subject, decl.module, decl.kind)
            body_size, meta_size = sum(body.values()), sum(meta.values())
            body_total += body_size
            meta_total += meta_size
            df.update(body.keys() | meta.keys())
            documents.append((decl.id, body, meta, body_size, meta_size))

        size = len(documents)
        rare_cut = max(1, int(size * 0.35))
        self._rare = {term for term, count in df.items() if count <= rare_cut}
        self._postings = defaultdict(list)
        weights = {term: log1p((size - n + 0.5) / (n + 0.5)) * _WEIGHTS[term[0]] for term, n in df.items()}
        for key, body, meta, body_size, meta_size in documents:
            strengths = {}
            for counts, length, total, weight in ((body, body_size, body_total, 1.0),
                                                   (meta, meta_size, meta_total, 0.5)):
                if not counts:
                    continue
                length_ratio = length * size / total
                penalty = 1.2 * (0.25 + 0.75 * length_ratio)
                for term, frequency in counts.items():
                    strengths[term] = strengths.get(term, 0.0) + weight * 2.2 * frequency / (frequency + penalty)
            for term, strength in strengths.items():
                self._postings[term].append((key, weights[term] * strength))

    @property
    def view_id(self) -> str:
        return self._view_id

    def suggest(self, task: str, *, view: ResolvedView, project: str = "", limit: int = 8,
                ranking: str = "anchored", runtime_role: str = "") -> list[dict]:
        """Return ID/score pairs in descending score and canonical ID order.

        Project terms can adjust the score of a task-supported hit. Unmatched
        and blank tasks return an empty list. The default anchored ranking
        requires rare task terms and a score cutoff. BM25 lists all task
        matches in score order up to the same nonnegative limit.
        A supplied runtime role limits the pool before applying the cutoff and limit.
        """
        if not isinstance(view, ResolvedView) or view is not self._view() or view.blocked:
            raise ValueError("Candidate index requires its original unblocked view.")
        if not isinstance(task, str) or not isinstance(project, str):
            raise TypeError("task and project must be strings")
        if not isinstance(runtime_role, str):
            raise TypeError("runtime_role must be a string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("limit must be a nonnegative integer")
        if ranking not in ("anchored", "bm25"):
            raise ValueError("ranking must be 'anchored' or 'bm25'")
        if limit == 0:
            return []
        terms = sorted(set(_terms(task)))
        required_bigrams = 1 if sum(kind == "bigram" for kind, _ in terms) == 1 else 2
        scores, bigrams, eligible = Counter(), Counter(), set()
        for term in terms:
            kind, word = term
            rare = term in self._rare
            anchor = rare and kind == "word" and (
                len(word) >= 3 or (len(word) >= 2 and word.isdigit()))
            for key, weight in self._postings.get(term, ()):
                scores[key] += weight
                if anchor:
                    eligible.add(key)
                if rare and kind == "bigram":
                    bigrams[key] += 1
        eligible.update(key for key, count in bigrams.items() if count >= required_bigrams)
        candidates = eligible if ranking == "anchored" else scores.keys()
        if runtime_role:
            candidates = candidates & self._ids_by_role.get(runtime_role, set())
        for term in sorted(set(_terms(project))):
            for key, weight in self._postings.get(term, ()):
                if key in candidates:
                    scores[key] += 0.25 * weight

        hits = []
        for key in sorted(candidates, key=lambda k: (-scores[k], k)):
            score = scores[key]
            if ranking == "anchored" and hits and (score < 0.38 * hits[0]["score"] or hits[-1]["score"] >= 2.2 * score):
                break
            decl = view.compiled.resolved_by_id.get(key)
            if (decl is None or decl.id != key or not _eligible(view, decl)
                    or (runtime_role and decl.runtime_role != runtime_role)):
                raise ValueError("Candidate view changed. Resolve it again and rebuild the index.")
            hits.append({"id": key, "score": score})
            if len(hits) == limit:
                break
        return hits
