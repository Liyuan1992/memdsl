"""Shared deterministic lexical tokenization for indexed query retrieval."""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from threading import Lock
from typing import AbstractSet, Callable, Iterable, List, Optional


LEXICAL_CONTRACT_VERSION = "memdsl.lexical.cjk-bigram.v1"
QUERY_WORD_RE = re.compile(r"[a-z0-9_]+|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f]+")

QUERY_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "of",
    "to", "in", "on", "at", "for", "and", "or", "not", "no", "my",
    "me", "i", "it", "its", "this", "that", "these", "those", "do",
    "does", "did", "how", "what", "when", "where", "which", "who",
    "why", "should", "would", "could", "can", "will", "with", "about",
    "into", "over", "please", "help", "going", "keep", "get", "make",
    "your", "you", "we", "our", "us", "if", "so", "as", "by", "from",
    "up", "out", "any",
})


def query_terms(text: str, *, stopwords: AbstractSet[str] = QUERY_STOPWORDS) -> List[str]:
    """Return normalized non-stopword terms while preserving input order."""
    terms = []
    for term in QUERY_WORD_RE.findall(str(text or "").lower()):
        if term in stopwords:
            continue
        if term.isascii() or len(term) == 1:
            terms.append(term)
        else:
            terms.extend(term[i:i + 2] for i in range(len(term) - 1))
    return terms


class LiteralIndex:
    """Bounded, process-local negative filter for repeated literal lookups.

    Supply normalized literals to prepare(). A non-None result from candidate()
    still requires exact matching and all applicable permission checks. Only
    deterministic normalizers may be reused. No text is stored in the index.
    """
    _WIDTH = 4096
    _STEP = 2048

    def __init__(self, *, max_entries: int = 16384, max_blocks: int = 32768):
        if any(type(n) is not int or n < 1 for n in (max_entries, max_blocks)):
            raise ValueError("positive cache limits required")
        self._limit = max_entries
        self._blocks = max_blocks
        self._weight = 0
        self._lock = Lock()
        self._cache = OrderedDict()

    @classmethod
    def _mask(cls, text):
        bits = bytearray(cls._WIDTH // 8)
        for n in range(0, len(text) - 3, 4):
            bit = hash(text[n:n + 4]) & (cls._WIDTH - 1)
            bits[bit >> 3] |= 1 << (bit & 7)
        return int.from_bytes(bits, "little")

    @classmethod
    def prepare(cls, literals: Iterable[str]) -> tuple:
        # Across the four alignments of a 16-character match, at least
        # three entire four-character words lie on the same sampling grid.
        result = set()
        for text in literals:
            if len(text) < 16:
                return ()
            result.update(cls._mask(text[start:16]) for start in range(4))
        return tuple(sorted(result))

    def candidate(self, text: str, normalize: Callable[[str], str],
                  requirements: tuple) -> Optional[str]:
        if not requirements or len(text) > (1 << 20):
            return normalize(text)
        key = normalize, hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
        with self._lock:
            found = self._cache.get(key)
            if found is not None:
                self._cache.move_to_end(key)
        if found is not None:
            if any((mask & required) == required for mask in found for required in requirements):
                return normalize(text)
            return None
        body = normalize(text)
        # The overlap covers any complete match straddling a block boundary.
        masks = tuple(self._mask(body[i:i + self._STEP + 12])
                      for i in range(0, len(body), self._STEP))
        if len(masks) <= self._blocks:
            with self._lock:
                if key not in self._cache:
                    while (len(self._cache) >= self._limit
                           or self._weight + len(masks) > self._blocks):
                        self._weight -= len(self._cache.popitem(last=False)[1])
                    self._cache[key] = masks
                    self._weight += len(masks)
        return body
