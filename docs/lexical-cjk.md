# CJK lexical retrieval

`query_terms` is shared by compilation and query scoring. Han runs use
overlapping character bigrams; standalone Han characters remain single terms.
Latin identifiers and English stopwords retain their existing behavior.
For example, `咖啡不加糖` indexes `咖啡`, `啡不`, `不加`, `加糖`.
This deterministic lexical approximation does not require vectors, a model,
language-specific dictionaries, or a host application. It does not perform
semantic paraphrase matching. A single character query does not match inside
a longer Han run; multi-character words are the intended retrieval unit.

Both indexed candidate selection and legacy scoring use the same tokenizer.
Compliance applicability uses the same Han bigrams with its own English
stopwords. Literal and regex guards keep their declared matching rules.
The synthetic `examples/bilingual-check` benchmark pairs Chinese, English
and mixed tasks with expected verdicts, applicable rules and exceptions.
`LEXICAL_CONTRACT_VERSION` participates in the compiled fingerprint, so old
ASCII-only compiled identities are not reused. Source files, review history,
and declaration IDs do not change. Recompile in-memory workspaces after
upgrading; persisted host caches must invalidate compiled products by their
contract fingerprint. No authority migration is needed.

Verification: `tests/test_lexical_cjk.py` first reproduced empty Chinese terms
and missing evidence; after the fix, Chinese and mixed queries return the
synthetic declaration while unrelated and empty-workspace queries miss.
The full suite passed 398 tests (5 existing skips) on Windows/Python 3.12.
CLI query, MCP inspect, wheel and sdist builds were also exercised locally.
No publication is implied by this local fix.
