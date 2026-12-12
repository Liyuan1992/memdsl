"""Shared deterministic lexical tokenization for indexed query retrieval."""

from __future__ import annotations

import re
from typing import AbstractSet, List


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
