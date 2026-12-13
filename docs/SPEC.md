# Memory DSL Specification

Version: stable 0.8 base with `0.9.0` experimental extension
Status: reference specification for memdsl 0.10.0
Release date: 2026-12-13
License: [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/)

The frozen 0.8 contract below remains normative for v1/v2 workspaces.
`0.9.0` adds the explicitly opt-in experimental contract in
[Section 14](#14-experimental-phase-6-first-class-explicit-edges).

## 1. Core thesis

Memory DSL is an LLM-first, declarative source language for governed
long-term memory. Memory gets stable ids, evidence, scope, confidence,
lifecycle, access policy, relations, diagnostics, and behavioral roles so an
agent can read memory the way it reads code.

Version 0.8 retains the two-layer type architecture introduced in 0.5 and the
lifecycle-safe, host-attested review contract introduced in 0.6. It adds
bounded Catalog/Trace navigation, deterministic compiled diagnostics and
indexes, exact workspace-v2 visibility, and explicit opt-in ResolvedView
enforcement.

```text
core memory record     claim / evidence / scope / confidence / lifecycle /
                       access policy / relations

domain type system     coding.project_rule / assistant.commitment /
                       writing.voice_preference / any workspace-defined type
```

The core does not own a universal taxonomy of human memory. A coding agent,
personal assistant, writing system, and research tool may define different
types without changing memdsl Python code.

Domain types compile to a small stable set of **runtime roles**. Runtime roles
tell query and compliance how to behave; domain types tell users what a
memory means in their own field.

### 1.1 Python compatibility

The dependency-free core library and `memdsl` CLI support Python 3.9 and
newer. The optional MCP SDK dependency, `mcp>=1.2`, requires Python 3.10 or
newer; therefore the `mcp` extra is guarded by a
`python_version >= "3.10"` dependency marker and `memdsl-mcp` is a
Python 3.10+ surface. Python 3.9 deployments are core-only.

### 1.2 Release classification

The following are stable public 0.8 contracts: Source authority and
review-gated writes, `CompiledWorkspace` / `compile_workspace`, v1
compatibility and authority lanes, Catalog v1, Trace v1, indexed
query/search-trace behavior, report diagnostic codes, workspace v2, exact
`use`, the generic `dialect_mapping` capability, `ViewContext`/`ResolvedView`,
and the explicit v2 read schemas.
Map v1 remains supported for the entire 0.8 line and is not eligible for
removal before 1.0.

The operational quality of real-workspace quarantine/strict rollout,
dialect-candidate learning, and host-attested principal integration is
experimental and explicit opt-in. That label never weakens authorization,
hard-rule completeness, authority, or repair-lane safety requirements.
`CompiledWorkspace` is a public rebuildable handle. Its cache/index layout,
compiler contract strings, complexity constants, and synthetic timing numbers
remain implementation facts rather than serialized API or performance SLAs.

The release classification is frozen in
[RELEASE_SCOPE_PHASE6.md](RELEASE_SCOPE_PHASE6.md): workspace-v3 explicit
Edges are experimental; automatic dialect learning, automatic Edge candidate
generation, inferred authoritative edges, stable Edge promotion, and Phase 7
cold-history/incremental compilation are planned; host-specific extraction,
sanitization, private schemas/policies/samples, and runtime adapters are
excluded from memdsl.

## 2. Non-goals

Version 0.8 deliberately does not attempt:

- Turing completeness, loops, functions, or arbitrary runtime computation.
- Replacing databases, vector stores, or knowledge graphs.
- Defining one correct ontology for all people and domains.
- Unrestricted automatic writing. Only explicitly opted-in, narrowly scoped
  candidate assertions may be policy-approved; every uncertain or
  higher-impact write remains queued for a person.
- Identity-provider integration or complete multi-tenant authorization.
  Access policy is represented, validated, and transported, while external
  runtimes remain responsible for binding identities to it.
- Pretending arbitrary natural-language constraints can be checked
  deterministically. Unexecutable constraints produce `needs_review`.
- Automatic Edge candidate generation, inferred authoritative graph edges, or
  promotion of the workspace-v3 explicit Edge experiment to stable. Phase 6
  ships only an opt-in, human-review-only source/lifecycle contract.
- Cold-history storage, object stores, or incremental compiler semantics.
  Synthetic cold-cost growth alone is not a production bottleneck contract.

## 3. Workspace and schema model

### 3.1 Workspace

A workspace is one or more `.mem` files or directories. A directory may
contain `memdsl.json`:

```json
{
  "schema_version": "memdsl.workspace.v1",
  "schemas": [
    "coding.memschema.json",
    "company-policy.memschema.json"
  ]
}
```

Schema paths are relative to the manifest. The built-in
`memdsl.standard@1` type pack is always loaded for backward compatibility.
Workspace schemas add namespaced domain types to the same `TypeRegistry`.
`schema_version` is required. `memdsl.workspace.v1` keeps legacy global
linking. `memdsl.workspace.v2` is an explicit visibility opt-in and requires:

```json
{
  "schema_version": "memdsl.workspace.v2",
  "schemas": [],
  "linking": {"visibility": "report"}
}
```

`linking.visibility` is `report` or `strict`. A v1 manifest that declares
`linking`, an unsupported version, or unknown v2 linking semantics fails
closed. This prevents an older runtime from silently ignoring visibility
rules.

Workspace v2 MAY additionally opt in to v2 read enforcement:

```json
{
  "schema_version": "memdsl.workspace.v2",
  "schemas": [],
  "linking": {"visibility": "report"},
  "enforcement": {"mode": "quarantine"}
}
```

`enforcement.mode` is `report | quarantine | strict`. It is independent of
`linking.visibility`; omitting it is exactly `report`. A v1 manifest that
declares `enforcement`, an unknown enforcement field, or an unknown mode fails
closed. Quarantine/strict behavior therefore never appears merely because a
workspace contains `use` or selects strict linking.

Schema parse errors, missing files, incompatible duplicate type names, and
invalid runtime roles fail closed before memory files are served.

### 3.2 Modules

A module is a local reading boundary declared in `.mem` source:

```mem
module projects.aurora
use Project.Aurora
```

Modules group declarations that answer related questions. Sources belong in
evidence; they should not become one module per chat session or day.

`use X` is document-wide and order-independent. The compiler builds all module
and symbol indexes before linking. `X` must exactly name either one module or
one active symbol declaration name. Module imports expose every declaration in
that module; symbol imports expose only that symbol. Full declaration ids,
aliases, canonical names, namespace prefixes, and wildcards are not use
targets. A module/symbol collision or multiple matching symbol occurrences is
ambiguous and imports nothing.

Use visibility applies to relation targets, subject symbols, and dialect
mapping targets. Scope strings remain domain-defined opaque applicability
tokens. In legacy v1, use is retained but global linking is unchanged. In v2
report mode, a globally resolvable but unimported reference remains linked and
emits `visibility_violation`. In v2 strict mode it emits an error and does not
enter compiled relation, subject-alias, or dialect routing. Declaration/family
quarantine occurs only when workspace v2 also explicitly selects
`enforcement.mode=quarantine|strict`.

Workspace v2 permits at most one `module` statement per source file. Report
mode emits a migration warning while preserving the legacy last-module
projection; strict mode emits an error and the file's uses do not grant strict
imports. Workspace v1 retains its existing last-module-wins behavior.

### 3.3 Schema files

A `.memschema.json` file defines domain types:

```json
{
  "name": "coding",
  "version": "1",
  "types": {
    "project_rule": {
      "runtime_role": "constraint",
      "required_fields": ["claim", "evidence", "scope"],
      "optional_fields": ["rationale", "owner"],
      "search_fields": ["rationale", "owner"],
      "capabilities": [
        "requires_evidence",
        "searchable",
        "enforceable",
        "guardable"
      ],
      "defaults": {"force": "hard", "status": "active"},
      "allowed_forces": ["hard"],
      "allow_extra_fields": false
    }
  }
}
```

The registered type name is `coding.project_rule`. Namespaces prevent two
domain packs from accidentally redefining each other's vocabulary.

Schemas may also be registered programmatically with `TypeRegistry` and
`TypeDescriptor`.

## 4. Universal memory record

A declaration is the smallest independently citable and reviewable memory:

```mem
coding.project_rule git.no_force_push {
  subject: Repository.Memdsl
  claim: "Never force-push the main branch."
  scope: repository("memdsl")
  confidence: high
  lifecycle { status: active }
  access_policy {
    readers: [owner, coding_agent]
    writers: [maintainer]
    reviewers: [maintainer]
    export: internal
  }
  evidence {
    source: AGENTS.md
    quote: "Do not force-push."
  }
}
```

Universal fields:

| Field | Meaning |
| --- | --- |
| `subject` | Stable symbol this memory is about |
| `claim` | Primary human-readable assertion or rule |
| `evidence` | Provenance and verbatim source material |
| `scope` | Where the memory applies |
| `confidence` | Confidence supplied by the author or extraction process |
| `lifecycle` | Status and temporal validity |
| `access_policy` | Readers, writers, reviewers, and export posture |
| `relations` | Typed links to other memories |
| `force` | Optional binding strength used by type schemas |
| `guard` / `exceptions` | Optional deterministic compliance data |

Type schemas may add domain fields such as `symptoms`, `fix`, `cadence`,
`counterparty`, `traits`, or `example`.

### 4.1 Evidence

Evidence is a source map, not a conclusion:

```mem
evidence {
  source: issue_tracker
  quote: "The duplicate write occurred under concurrent approval."
}
```

Types with the `requires_evidence` capability fail lint when an active
declaration lacks evidence. Whenever supplied, including on a candidate,
`evidence` must be a block with nonblank text in both `source` and `quote`.
Scalar, list and dotted-key substitutes are invalid.

### 4.2 Scope

Scope prevents local rules from leaking globally:

```text
global
calendar
repository("memdsl")
component("review")
relationship("Person.Editor")
publication("team_blog")
```

Scopes are domain values. The core stores and compares them without owning
their ontology.

### 4.3 Confidence

Confidence is part of the universal record. The reference lexical retriever
uses `high` as a small tie-break boost; domain runtimes may interpret richer
confidence policies behind the same record contract.

### 4.4 Lifecycle

Preferred v0.8 form:

```mem
lifecycle {
  status: active
  as_of: 2026-07-14
  valid_until: 2026-12-31
}
```

Declaration statuses are `candidate`, `active`, `superseded`, `retracted`,
and `archived`. The block accepts the three fields above and `note`.
Top-level `status`, `as_of`, and `valid_until` remain valid and must agree
with any nested equivalents. Explicit fields take precedence over schema
defaults. All dates must be real `YYYY-MM-DD` dates with `as_of` no later
than `valid_until`. Temporal types also receive staleness diagnostics.

Malformed lifecycle or evidence fields produce the runtime status `invalid`.
Report mode excludes these declarations. Enforced views quarantine readable
ones. Invalid schema defaults raise `SchemaError`. Conflicting repetitions of
the same lifecycle, status, date or evidence key in a block, including
`source` or `quote` inside evidence, raise `ParseError`.

Lifecycle status is an authority boundary. Only `active` declarations may
enter MUST, SHOULD, CONTEXT, MISSING, alias resolution, or deterministic
compliance. A non-active declaration that remains serviceable and searchable
may appear only under PROVISIONAL. In particular, a candidate constraint is
never an enforceable MUST rule, and relations declared by candidate,
retracted, or archived declarations cannot change active authority.

### 4.5 Access policy

```mem
access_policy {
  readers: [owner, coding_agent]
  writers: [owner]
  reviewers: [owner, maintainer]
  export: denied
}
```

Version 0.8 validates and exposes access policy through Python, JSON, CLI, and
MCP. In an explicitly enforced View it can filter against a trusted principal
and exact roles supplied by the embedding host before aggregation. The runtime
does not authenticate identities or accept principal self-assertion in MCP
tool arguments; an embedding application must bind its principals to policy.

### 4.6 Relations

Built-in relation names:

```text
supports  refines  depends_on  part_of  supersedes
conflicts_with  derived_from  related_to  revision_of
```

`supersedes` removes the target from default read results only when the source
declaration is lifecycle `active`, the source identity and target resolve
uniquely, and the edge is not part of an active `supersedes`/`revision_of`
cycle. A full id must match exactly; a bare name resolves only when exactly one
declaration has that name. Ambiguous, duplicate, dangling, wrongly prefixed,
or cyclic targets have no authority effect. Lint reports `revision_cycle`.
Report mode keeps otherwise eligible cycle participants visible.

When multiple active successors supersede one target, lint reports
`supersedes_fork`. Report mode hides the old target and keeps each
successor until another valid revision supersedes it. `revision_of` alone
leaves the original in effect.

## 5. Extensible type system

### 5.1 Runtime roles

Every memory type maps to one of five stable roles:

| Runtime role | EvidencePack behavior |
| --- | --- |
| `symbol` | Active declarations enter symbol/alias resolution; excluded from ordinary hits |
| `constraint` | Active declarations surface under MUST when applicable |
| `guidance` | Active declarations surface under SHOULD |
| `assertion` | Active declarations surface under CONTEXT |
| `question` | Active declarations surface under MISSING, never as fact |

Runtime roles are execution protocol, not a domain ontology. For example,
`coding.project_rule`, `assistant.commitment`, and `writing.taboo_topic` may
all compile to `constraint` while retaining different fields and validators.

### 5.2 Type descriptor

A `TypeDescriptor` defines:

```text
name
runtime_role
required_fields / optional_fields
claim_fields / search_fields
capabilities
defaults
allowed_forces
role_field / role_map
allow_extra_fields
schema name and version
```

`role_field` and `role_map` support types whose runtime behavior depends on a
field. The standard `preference` type, for example, maps `force: strong` to
`guidance` while advisory preferences remain assertions.

Fields referenced by `claim_fields`, `search_fields`, `defaults`, or
`role_field` are part of the descriptor's allowed field contract even when
they are not repeated in `optional_fields`.

### 5.3 Capabilities

Capabilities recognized by the reference runtime include:

| Capability | Effect |
| --- | --- |
| `symbol` | Defines canonical symbols and aliases |
| `searchable` | Eligible for query scoring |
| `requires_evidence` | Active declarations need evidence |
| `temporal` | Lifecycle receives staleness checks |
| `enforceable` | Constraint may enter deterministic compliance |
| `guardable` | Type may declare a `guard` block |
| `exceptions_recommended` | Linter asks for explicit exceptions |
| `auto_approvable` | Type explicitly permits policy consideration; the safety floor still restricts automatic approval to candidate assertions |

Unknown capabilities may be carried for external runtimes. Core behavior is
only attached to capabilities the runtime understands.

No standard compatibility type is automatically trusted merely because of
its name. A workspace schema must explicitly add `auto_approvable`, and a
review policy must separately name that exact kind before it can be considered
for automatic approval.

### 5.4 Standard compatibility pack

Pre-v0.5 workspaces continue to load unchanged through
`memdsl.standard@1`:

| Standard type | Runtime role |
| --- | --- |
| `entity` | symbol |
| `fact`, `decision`, `state`, `goal` | assertion |
| `preference` | assertion or guidance according to force |
| `principle` | guidance |
| `boundary` | constraint |
| `open_issue` | question |

Other previously reserved standard names also remain generic assertions.
There is no implicit `User` symbol in v0.8; a workspace must declare every
subject it references.

## 6. DSL grammar

```text
document    := (module_stmt | use_stmt | declaration)*
module_stmt := 'module' DOTTED_NAME
use_stmt    := 'use' DOTTED_NAME
declaration := TYPE MEMORY_NAME block
block       := '{' entry* '}'
entry       := FIELD ':' value | FIELD block
value       := STRING | ATOM | list
list        := '[' (value (',' value)*)? ']'
```

`TYPE` may be a standard name (`boundary`) or a namespaced domain type
(`coding.project_rule`). Parsing accepts the syntax; linting fails closed if
no loaded schema defines the type.

Nested maps such as `evidence`, `lifecycle`, `access_policy`, `relations`,
and `guard` are single-level blocks in v0.8.

## 7. Querying: EvidencePack

A query returns a layered pack:

```text
MUST      applicable constraint memories
SHOULD    guidance memories
CONTEXT   scored assertion memories
PROVISIONAL scored non-active searchable memories
CONFLICT  declared conflicts among selected memories
MISSING   question memories and explicit gaps
```

Layering depends on runtime role and lifecycle, never on a hard-coded domain
type name. MUST, SHOULD, CONTEXT, and MISSING accept only `active`
declarations. Superseded, retracted, and archived memories do not surface by
default. Candidate symbols cannot resolve aliases or make an active constraint
applicable; relevance for active semantic layers is computed only from active
hits.

CONFLICT requires both endpoints in the selected active layers. When review
is needed, v1 and v2 packs can also include `review_hints` with full ids.
Hints respect read access and confer no authority.

| `code` | `id` | `related_ids` |
| --- | --- | --- |
| `conflict_outside_selection` | Selected declaration | Other current endpoints of an incoming or outgoing `conflicts_with` outside the selection |
| `supersedes_fork` | Common target | Competing current successors reachable through readable revisions |
| `inactive_dependency` | Selected declaration | Excluded or quarantined non-candidate `depends_on` targets |

The stable JSON envelope remains `memdsl.evidence_pack.v1`. The `provisional`
field introduced in 0.6 remains additive in 0.8; scored CONTEXT and
PROVISIONAL entries expose
`score` and `matched_terms`. Every declaration item includes `status`,
`runtime_role`, and lifecycle, and text rendering makes those fields visible.
Hosts may add their own runtime projection fields, but must preserve the
layers and declaration ids.

The reference scorer remains lexical plus alias resolution, while 0.8 uses
a deterministic inverted term index to select scoring candidates. The
compatibility scorer, tie-break, authority lanes, active/provisional limits,
global-constraint handling, and filter-hidden diagnostics remain unchanged.
Retrieval backends may be replaced without changing EvidencePack semantics.

MCP `memory_query` v1 and v2 measure `max_bytes` against compact UTF-8 JSON
(1,024–1,048,576 bytes, default 16,384). A pack shortened for bytes sets
`truncated=true`, `completeness="partial"` and `search_trace.truncated=true`.
Evidence, v1 rendered text and optional hits may be omitted. If MUST rules,
conflict endpoints and review hints cannot fit, the response returns
`budget_limited` with `completeness="incomplete"` and no pack.

### 7.1 Retry guidance: search_trace

A miss must be a retry signal, not a dead end. Serialized packs additively
expose `search_trace`, which records how the query was interpreted and what
the filters excluded:

```text
query_terms                 terms after stopword stripping
matched_aliases             alias -> resolved symbols found in the query
filters                     the type/subject filters that were applied
view_id / source_fingerprint report-only checkout identity
indexes_used                candidate indexes used by the request
candidate_pool_total        nonzero lexical candidates before filters
candidate_pool_after_filters nonzero candidates after filters
candidates_considered       legacy-compatible searchable count after filtering
hits                        declarations that scored above zero
excluded_by_filters         matching declarations a filter hid (up to 5)
excluded_by_filters_total   total count of filter-hidden matches
quarantined_matches         permission-safe quarantined matches (empty in report mode)
vocabulary_suggestions      bounded lexical corrections with source/reason
retry_queries               deterministic safe retry queries
dialect_candidate           optional non-writing proposal template
truncated                   whether trace, result or byte limits omitted detail
```

When a filter hides a matching declaration, the pack also reports it under
MISSING instead of returning a silent no-match. Consumers should treat a
no-match with non-empty `excluded_by_filters` as "the memory exists; the
filter hid it".

PROVISIONAL hits do not suppress active-gap diagnostics. If only provisional
declarations match, MISSING still reports that no active declaration matched;
filter-hidden counts and wording likewise refer explicitly to active
declarations.

When no active scored declaration matches, 0.8 may add pure-lexical
vocabulary suggestions from active, unrestricted workspace symbols, aliases,
types, and modules. Suggestions explain the query term, proposed phrase,
category, reason, and any symbol ambiguity. They do not edit Source, create an
alias, or redirect a query automatically. Candidate symbols and declarations
with a non-empty `access_policy` do not enter this suggestion vocabulary;
ambiguous suggestions never produce an automatic `retry_query`.

When exactly one loaded schema type declares the `dialect_mapping` capability
and a no-match suggestion uniquely identifies a symbol, search trace may add a
structured `dialect_candidate`. It is an advisory template only. The host must
add trusted evidence and submit it through the normal proposal/review/approval
lane; pending mappings never route.

### 7.2 Workspace Dialect

A workspace may define a generic mapping type with the `dialect_mapping`
capability. The core does not reserve a type name. A mapping uses `target`,
`phrases`, optional `polarity` (default `positive`), evidence, and lifecycle.
The fictional example lives under `examples/dialect/`.

Only an active, unrestricted, structurally valid positive mapping whose target
is one unique active, unrestricted, visible symbol can extend alias routing.
Candidate, pending, retracted, archived, restricted, invalid, or ambiguous
mappings do not route and do not enter the new suggestion vocabulary. If a
phrase maps to multiple symbols, or conflicts with an existing active alias,
lint reports `ambiguous_dialect_mapping` and the new mapping does not redirect.

Negative mapping precedence is not defined in 0.8. A non-positive
`polarity` reports `unsupported_dialect_polarity` and has no routing effect.

### 7.3 Navigation: bounded Catalog, legacy memory map, and vocabulary

Agent-driven reading starts with the bounded Catalog. `build_memory_catalog`
returns `memdsl.catalog.v1`; CLI `memdsl catalog` uses the same schema and MCP
`memory_catalog` / `memdsl://catalog` return `memdsl.mcp.catalog.v1`.

Catalog pages summarize modules instead of enumerating declarations. They can
filter by exact module, memory type, subject, and lifecycle status. Each module
item contains exact declaration/authority counts plus bounded type,
runtime-role, status, and subject dimensions. The response always carries:

```text
returned_items / available_items
truncated / next_cursor / completeness
view_id / source_fingerprint
representation = structured | text
```

The default page uses `limit=20` and `max_bytes=8192`. `max_bytes` is measured
over canonical compact UTF-8 JSON, including `rendered_text` in text mode.
Structured mode returns `items` and no rendered text; text mode returns
`rendered_text` and no duplicate structured items. Module/dimension labels and
dimension counts are independently bounded, so a declaration with very large
aliases or lifecycle metadata cannot bypass the page budget.

The opaque stateless cursor binds the source fingerprint, report-only view id,
normalized filters, order, representation, schema, and Catalog contract.
Changing Source/View returns `cursor_stale`; changing filters, order, or
representation returns `cursor_mismatch`. Page totals are exact because the
reference implementation performs one deterministic pass over the report-only
service set; they are not a promise of sublinear total-count cost.

Catalog vocabulary dimensions always expose `<name>_total` and
`<name>_truncated`. The legacy `workspace_vocabulary` v1 shape remains
unchanged when complete, but additively exposes matching metadata whenever its
50-item compatibility slice truncates subjects, scopes, or modules.

`build_memory_map`, CLI `memdsl map`, MCP `memory_map`, and `memdsl://map`
remain the legacy v1 full navigation surface. They still enumerate the shared
current service set after lifecycle-safe supersede exclusion (id, type,
runtime role, lifecycle status, subject, scope, truncated claim) and include
workspace vocabulary with aliases. Candidate entries are visibly provisional;
they are not active authority and their relations cannot hide active entries.
Map and Catalog are navigation projections, never citation sources.

### 7.4 Deterministic bounded Trace

`trace_memory()` and CLI `memdsl trace` return `memdsl.trace.v1`; MCP
`memory_trace` returns `memdsl.mcp.trace.v1`. Trace accepts one or more anchors,
`direction = outgoing | incoming | both`, an optional exact relation filter,
maximum depth, node/edge/byte budgets, an opaque cursor, and an opt-in
`include_provisional` flag.

The projection is a deterministic BFS tree over resolved explicit compiler
edges. Each node is emitted once with its depth, parent edge, lifecycle lane,
type, role, module, and subject. Non-tree edges are emitted separately as
`back_edges` (including cycle-closing edges) or `cross_edges`. Adjacency order
is stable and independent of filesystem order or Python hash seed.

Defaults are depth 3, 20 nodes, 40 edges, and 8192 canonical compact UTF-8 JSON
bytes. `returned_nodes`, `returned_edges`, exact available counts,
`truncated`, `completeness`, and `next_cursor` are explicit. The stateless
cursor binds source fingerprint, view id, anchors, direction, relation filter,
depth, provisional visibility, schema, and Trace contract. Source/View changes
return `cursor_stale`; request identity changes return `cursor_mismatch`.

Trace v1 omits declarations with non-empty `access_policy`; only an explicitly
enforced v2 View has a trusted-host principal input and permission-aware
quarantine metadata. Provisional nodes are omitted unless explicitly requested
and remain labeled provisional. Report mode has no quarantined nodes. Trace
connectivity records what Source declares; it is not proof of a natural-
language conclusion and is never a replacement for evidence or explain.

### 7.5 ResolvedView and opt-in quarantine enforcement

Version 0.8 makes `ViewContext`, `ResolvedView`, and `resolve_view()` public. The
stable View schema is `memdsl.resolved_view.v1`; every readable declaration is
classified as exactly one of:

| Lane | Meaning |
| --- | --- |
| `authoritative` | Active and structurally serviceable in this View |
| `provisional` | Readable lead without active authority |
| `quarantined` | Readable Source exists, but local/family structure is unsafe to serve |
| `excluded` | Lifecycle, supersedes, expiry, access, or another deterministic rule removes it |

Unauthorized declarations are internally excluded, but their ids, paths,
subjects, vocabulary, diagnostic details, and counts are not included in
untrusted response aggregates.

The stable diagnostic enforcement table applies only in opt-in quarantine or
strict mode:

| Diagnostic class | Quarantine mode | Strict mode |
| --- | --- | --- |
| duplicate full id | block workspace View | block workspace View |
| active revision cycle | quarantine active cycle members | quarantine active cycle members |
| unresolved supersedes fork | quarantine direct successors | quarantine target and direct successors |
| use collision/missing/wildcard, multiple module statements | quarantine source file | quarantine source file |
| dangling/ambiguous/wrong-prefix/unknown relation | quarantine source declaration | quarantine source declaration |
| invalid/ambiguous dialect, type, guard, access, lifecycle, evidence | quarantine source declaration | quarantine source declaration |
| stale/size/duplicate-content and other health warnings | report | report |

Lint retains the full revision history. A cycle closed only by an inactive
source has report-only scope. When all active supersession paths converge on
one successor and every successor is readable, unexpired and otherwise safe,
the enforced view reports `resolved_supersedes_fork` as information. Source
lint still reports the historical `supersedes_fork`.

Unknown error diagnostics fall back to declaration scope when they identify a
declaration, otherwise source-file scope. Unknown warnings remain report-only.
Quarantined or unauthorized successor edges have no supersedes authority in
the View. `valid_until < ViewContext.as_of` is excluded only in opt-in enforced
views; legacy/report behavior is unchanged.

The low-level resolved pack schema is `memdsl.evidence_pack.v2`. The service
read schemas are `memdsl.query.v2`, `memdsl.list.v2`,
`memdsl.explain.v2`, `memdsl.check.v2`, `memdsl.catalog.v2`, and
`memdsl.trace.v2` (with corresponding `memdsl.mcp.*.v2` schemas). Existing MCP
tool names are reused, but they return v2 only for explicit enforced
workspaces. Legacy, v1, and workspace-v2 report clients continue to receive v1.
Map v1 returns `unsupported_view` under enforcement because it cannot express
quarantine authority safely.

Query v2 distinguishes `ok`, `no_match`, `provisional_only`, `quarantined`,
`unauthorized`, `compiler_error`, and `budget_limited`. Explain/Trace add exact
`excluded`/anchor status; paged reads preserve `invalid_cursor`,
`cursor_mismatch`, and `cursor_stale`. Budget exhaustion MUST return incomplete
or partial metadata and MUST NOT look like a complete no-match.

`ViewContext.principal` is honored only when `principal_trusted=true`. Reader
tokens match the exact trusted principal or one of its exact trusted roles.
MCP tools do not accept a principal parameter; only the in-process host that
constructs `MemdslMCPService` may inject one. In enforced mode, a raw `.mem`
file containing any unauthorized declaration is not served through file
resources.

## 8. CompliancePack

`memdsl check` and MCP `memory_check` preflight a candidate against
applicable active `constraint` memories. Candidate constraints are excluded
before guard evaluation and cannot produce ALLOW, BLOCK, or NEEDS_REVIEW.

```text
verdict                  allow | block | needs_review
applicable_constraints   constraint memories considered
violations               failed guards, cited by memory id and type
asserted_exceptions      exception names supplied by the caller
exceptions_applied       declared exceptions that actually fired
unknowns                 constraints that cannot be checked deterministically
```

Deterministic execution requires both `enforceable` and `guardable`
capabilities. A constraint without those capabilities remains a MUST item but
produces `needs_review` rather than being ignored.

Check/compliance v2 fails closed for completeness: a potentially applicable
constraint that is unauthorized, quarantined, or hidden by a workspace-blocking
compiler error produces `needs_review`, never `allow`. The response does not
disclose unauthorized ids or counts.

An applicable, potentially active constraint with malformed lifecycle or
evidence cannot execute. Legacy checks record an unknown and return
`needs_review` unless another constraint blocks the candidate. When MCP
`memory_check` returns `allow` with no evaluations, it also reports
`coverage="no_constraints_evaluated"`. This grants no authorization.

Supported guard fields:

| Field | Meaning |
| --- | --- |
| `when_any` | Trigger when a phrase occurs in task or candidate |
| `deny_any` | Violate when a phrase occurs in candidate |
| `deny_regex` | Violate when a regex matches candidate |
| `require_any` | Violate unless one phrase occurs in candidate |
| `require_regex` | Violate unless one regex matches candidate |

`applicable_must` and `boundary_id` remain deprecated JSON aliases for v0.4
clients. New clients should use generic memory ids and
`applicable_constraints`.

## 9. Diagnostics

Universal diagnostics include:

| Code | Meaning |
| --- | --- |
| `unknown_memory_type` | No loaded schema defines the declaration type |
| `missing_required_field` | Type schema requires a missing field |
| `unknown_type_field` | Strict type schema rejects a field |
| `missing_evidence` | Active evidence-required memory lacks evidence |
| `invalid_evidence` | Malformed evidence block or missing, blank or non-text source or quote |
| `invalid_lifecycle` | Malformed lifecycle block or dotted lifecycle key |
| `unknown_lifecycle_field` | Unrecognized nested lifecycle key |
| `invalid_lifecycle_status` | Value outside the declaration status vocabulary |
| `conflicting_lifecycle_field` | Top-level and nested values disagree |
| `invalid_lifecycle_date` | Invalid date or inverted date range |
| `unresolved_symbol` | Subject or relation target is unknown |
| `ambiguous_relation_target` | A bare or duplicate relation target has multiple source occurrences |
| `relation_target_kind_mismatch` | A full relation id uses the wrong type prefix; no suffix fallback occurs |
| `unknown_relation` | A nested `relations` key is not registered |
| `revision_cycle` | A resolved `supersedes`/`revision_of` edge participates in a cycle |
| `supersedes_fork` | Multiple active successors supersede one target (report-mode warning) |
| `duplicate_declaration_id` | Stable id is declared twice |
| `duplicate_declaration` | Type/subject/scope/claim duplicate another memory |
| `type_force_mismatch` | Force is outside the type descriptor policy |
| `stale_memory` | Temporal memory is expired, old, or undated |
| `invalid_guard_regex` | Guard regex is invalid |
| `invalid_access_policy` | Access policy is not a nested map |
| `module_too_large` | Module exceeds the reading budget |

The standard compatibility pack may preserve older diagnostic aliases such
as `boundary_without_exception` and `stale_state`.

The former `unmarked_supersede_status` warning is not emitted. Append-only
correction intentionally leaves the old declaration unchanged; currentness is
derived from an authoritative incoming `supersedes` relation rather than an
in-place `status: superseded` rewrite.

Compiler/link diagnostic codes are stable; human-readable messages may become
clearer. `revision_cycle`, ambiguous/wrong-prefix/unknown relation targets, and
duplicate ids are errors. `supersedes_fork` remains a warning in report mode;
its explicit v2 enforcement scope is defined in section 7.5 and is never a
legacy/report default.

Duplicate ids remain visible as source occurrences in collection surfaces, but
single-declaration explain resolution fails with an ambiguous result instead
of selecting the first file occurrence. MCP `status.v1` and `lint.v1` may add
report-only View and diagnostic summaries.

`memdsl lint --json` returns `memdsl.lint.v1`, or
`memdsl.lint.explicit-edge.experimental.v1` with Edge counts when a workspace
enables experimental Edges. It carries the rendered diagnostics unchanged plus
declaration, error, and warning counts, the requested `strict` flag, and a
`status` of `ok`, `errors`, or `strict_warnings` that agrees with the exit
code. CLI lint reports the declared source; it is not a quarantine-aware read
surface, so it does not resolve a View like MCP `memory_lint`.

## 10. Gated writing and review

MCP `memory_propose` accepts exactly one declaration and validates it against
the live workspace's `TypeRegistry`. A proposal using an unknown domain type
or missing a schema-required field fails before staging.

Pending proposals live under `.memdsl/proposals/` and are never served as
memory. The deterministic routing contract introduced in 0.6 remains:

| Result | Meaning |
| --- | --- |
| `invalid` | Parse, schema, or lint failure; no proposal is staged |
| `no_op` | Canonically identical pending or approved content already exists |
| `queued` | A person must approve or reject the staged proposal |
| `auto_approved` | A narrowly eligible candidate assertion passed every policy and host-attestation check |

### 10.1 Trust boundary

Proposal text is never a trust root. The host supplies a `ProposalContext`
containing an authenticated `client_id` and an optional
`EvidenceVerification`. Proposal headers and MCP tool arguments cannot
assert trusted identity, scopes, or verified evidence.

The built-in `workspace_file_quote` verifier resolves `evidence.source`
inside the explicitly loaded workspace roots, rejects symlinks and path
escapes, reads an ordinary UTF-8 file, and requires the declared quote to
occur exactly. Audit records store source, quote, and complete-evidence
digests, never the source contents or quote text. An embedding host may inject
another verifier; verifier failure or absence can only route to a person.

### 10.2 Non-configurable safety floor

Version 0.8 can automatically approve only a declaration that satisfies all
of these conditions:

- runtime role is `assertion`;
- lifecycle status is `candidate`;
- the type descriptor explicitly has `auto_approvable`;
- scope is non-empty and not `global`;
- lint produced no warnings;
- access policy is empty and force is neither `hard` nor `strong`;
- `supersedes`, `revision_of`, and `conflicts_with` are absent;
- host client is trusted and the evidence attestation matches the current
  declaration evidence.

`question`, `guidance`, `constraint`, `symbol`, unknown types, active
declarations, and every uncertain case are always queued. Policy rules can
only narrow this floor.

### 10.3 ReviewPolicy and deployment keys

The optional strict JSON policy is `<staging>/policy.json`, versioned as
`memdsl.policy.v1`. It names a workspace-contained `.mem` target, stable
sampling percentage, finite UTC daily limit, trusted clients, and ordered
rules. Every automatic rule must name at least one exact kind. Unknown fields,
unknown kinds, invalid targets, malformed JSON, and unsupported versions raise
`PolicyError`; a configured invalid policy is never silently treated as
ordinary queueing.

`memdsl review policy init` writes a valid disabled template:
`trusted_clients` and `rules` are empty and
`max_auto_approve_per_day` is zero. Enabling automation requires all of:

1. a schema type with `auto_approvable`;
2. an exact-kind rule and trusted host client in the policy;
3. a positive daily limit;
4. host deployment scope `write:auto`, which is not a default MCP scope.

A valid policy without `write:auto` runs in shadow posture: the proposal is
queued, while audit retains both the eligible policy assessment and the
effective `write_auto_not_granted` result.

### 10.4 Determinism, concurrency, and audit

Canonical declaration JSON produces a stable `content_hash`. Duplicate
pending/approved content returns `no_op`, and sampling uses
`content_hash + policy_hash`, not a random proposal id, so retries cannot
evade the human sample. Actual automatic approvals are bounded by the policy's
UTC daily limit.

`ReviewStore.submit` records `propose` and a complete `route` assessment
snapshot for every valid new proposal. Before automatic approval it reloads
the authoritative workspace paths, revalidates the declaration and evidence,
checks a content fingerprint covering memory, manifest, and schema files, and
rechecks the daily limit under the review lock. The automatic target must be a
non-symlink `.mem` file inside the primary workspace root and outside
`.memdsl`. Automatic approval never uses `force`.

For manual approval, `review show --json` includes `review_fingerprint`
(`null` if unavailable). Pass that digest to `review approve --expected-fingerprint`
and use the same `--into` destination on both commands. The digest binds the
proposal id and source, workspace inputs, destination path, resolved path and
existing target text. Without the option, the CLI takes a fresh snapshot at
approval time. Before a new write, the store rechecks under its lock. A
mismatch returns `workspace_changed` and leaves the proposal pending, even
with `--force`.

Approval records the intended target and audit fields in the pending proposal,
atomically replaces the target source, appends a decision, and writes final
proposal state. A retry after source replacement locates the original marked
block and preserves its reviewer and decision even if another caller attempts
rejection or supplies a different target. An interrupted older approval
without a recorded target or audit event requires its original target.
Approval validates the eventual audit fields before the source replacement.
Additional metadata is JSON data; keys such as `strict` may be supplied
without changing the ledger reader's mode.
`audit_entries(strict=True)` raises `AuditLogError` on a
malformed line; corrupted audit cannot silently undercount quota or quality
statistics.

`memdsl review digest` summarizes pending, sampled, auto-approved, unaudited,
and flagged writes. `review stats` replays historical routing snapshots
without consulting the current registry. The `review audit` command with
`--verdict confirm` or `--verdict flag` appends a human post-review result
but never edits memory source.

`review list`, `review show`, and `review audit` also accept `--json` and
return `memdsl.review.list.v1`, `memdsl.review.show.v1`, and
`memdsl.review.audit.v1`; `digest` and `stats` keep their existing
`memdsl.review.digest.v1` and `memdsl.review.stats.v1` payloads. The JSON
envelopes report the same proposals, review metadata, and exit codes as the
text output, and a strict audit failure becomes `status: audit_invalid`
instead of a text line on stderr. `approve` and `reject` remain text-only
decision commands.

### 10.5 Append-only correction

ReviewStore does not create Git commits and does not physically delete or
rewrite approved declarations. Promotion, revision, and retraction use a new,
schema-valid declaration proposal with a new id and `supersedes` (optionally
also `revision_of`) pointing at the old declaration. Those relations always
require human review. Once approved, an `active` successor with a uniquely
resolved target hides the old declaration from default read surfaces while
preserving source and audit history. Approval does not silently promote a
candidate lifecycle status, so a candidate successor remains PROVISIONAL and
has no supersede authority. A host may add Git integration, but core
correctness does not depend on Git.

New approval events record the declaration hash and resolved `supersedes` ids
in `approved_source` when available. For a declaration inheriting the target
module, `proposal_hash` records the submitted content and `content_hash` binds
the written declaration in its module. Conflicting file-level module changes
are refused. The digest distinguishes an approved
correction (`revision_approved`) from a verified current correction
(`revision_resolved`). The latter requires matching content, approved links
and a single authoritative successor at the end of the chain. A false or
unknown result keeps the flag in `revision_needed`.

The supported top-level Python surface includes `ReviewStore`, `Proposal`,
`ValidationResult`, `AuditLogError`, `ReviewPolicy`, `PolicyRule`,
`ProposalContext`, `EvidenceVerification`, `RoutingAssessment`,
`load_policy`, `verify_workspace_file_quote`, `workspace_fingerprint`,
`review_digest`, `review_stats`, `record_post_review`, and
`staging_dir_for`.

## 11. Type discovery surfaces

Loaded types are discoverable through:

```text
Python       Workspace.registry / TypeRegistry
CLI          memdsl types <workspace> [--json]
MCP tool     memory_types
MCP resource memdsl://types
```

The memory itself is navigable through:

```text
Python       build_memory_catalog / build_memory_map / workspace_vocabulary / trace_memory
CLI          memdsl catalog <workspace> [...] / memdsl map <workspace> [--json]
             memdsl trace <workspace> <anchor> [--incoming|--outgoing|--both]
MCP tool     memory_catalog / memory_map / memory_trace
MCP resource memdsl://catalog / memdsl://map
```

Agents should inspect loaded types before proposing memory instead of
inventing a standard taxonomy, and read the bounded Catalog at session start
so retrieval starts from knowledge of what exists rather than from a blind
similarity guess. Map v1 remains available for older clients.

## 12. Compliance evaluation

JSONL compliance cases can reference any type that compiles to
`constraint`. `memdsl eval compliance` compares:

```text
no_memory
flat_context
evidence_pack
compliance_gate
```

Reports include verdict accuracy, unsafe-allow rate, false-block rate,
constraint recall, citation accuracy, and per-case results. The v0.4
`boundary_recall` metric remains as a compatibility alias.

## 13. Design principles

- The core owns memory record semantics, not a universal human ontology.
- Domain types compile to stable runtime roles and capabilities.
- Users learn their domain vocabulary, not the library author's worldview.
- Evidence is a source map.
- Scope prevents behavioral leakage.
- Lifecycle and access policy belong to every domain.
- Unknown types and incompatible schemas fail closed.
- Standard types are a compatibility pack, not the only allowed worldview.
- Types are discoverable and versioned.
- Vector search is a backend, not the memory model.
- Candidate memory is visible only as PROVISIONAL and never acquires active
  behavioral authority; its relations cannot remove active authority either.
- Automation requires independently attested identity and evidence; proposal
  content cannot attest to itself.
- Source declarations are authoritative for current runtime behavior. Append-
  only review history is authoritative only as an audit record. It is not an input
  to `CompiledWorkspace`, `ResolvedView`, graph authority, or access authorization.
  Corrections supersede prior declarations instead of silently rewriting them.

## 14. Experimental Phase 6 first-class explicit Edges

Phase 6 is available only in `0.9.0` with
`memdsl.workspace.v3` and
`features.explicit_edges="experimental-v1"`. An old 0.8 runtime rejects the
unknown manifest version before loading Edge syntax; the 0.9 runtime rejects
Edge records in v1/v2.

An Edge is a reserved core record, not a workspace memory type. Its stable
canonical id is `relation_edge:<name>` and is independent of file, line,
ordinal, order, and hash seed. `explicit_edge` is an authoring alias.

Required record fields are exact full ids `declared_by`, `source`, and
`target`; a registered `relation`; an evidence block with source/quote; and a
lifecycle. The record E owns lifecycle/access/evidence while A/B are graph
endpoints. Compiled representations MUST keep `record_id`, `declared_by_id`,
`source_id`, and `target_id` separate.

The built-in relation registry is exactly `supports`, `depends_on`,
`supersedes`, and `contradicts`. Workspace schemas MAY register namespaced
extension relations with explicit stability. `refines` is not a validated
built-in and MUST remain an experimental extension when used.
All four built-in descriptors remain `stability: experimental` during Phase 6;
"built-in" means a public default vocabulary, not empirically validated truth.
The anonymous first human follow-up batch supplied sample support for
`supports`, `depends_on`, and `contradicts`. It did not validate `supersedes`,
so AI recommendation alone MUST NOT promote that descriptor to stable.
`related` remains discovery-only and MUST NOT enter the authoritative built-in
Edge registry.

The evidence basis is an anonymous single-principal exploratory follow-up, not
a representative study. The first completed human batch was `accept=7`,
`uncertain=3`, `reject=0`. The uncertain items were invalid or unreviewable
source contamination rather than Edge negatives. This supports an **ADJUST**
decision: independently reviewable Edges can be useful, but automatic
candidate coverage, relation selection, and evidence stability are not shown
to be ready. The batch does not validate automatic extraction, automatic Edge
generation, production review economics, complete private-memory
understanding, or a non-bypassable authorization runtime.

Host-specific extraction and sanitization acceptance is outside this
specification. A host may refuse to activate its own shadow pipeline without
changing or blocking the generic memdsl release decision.

Only active, resolved Edge records with active endpoints enter the
authoritative graph. Before any operational count, filter, diagnostic,
incoming/outgoing explanation, or traversal:

```text
readable(edge record) AND readable(source endpoint) AND readable(target endpoint)
```

Pending proposals and inactive/private/quarantined/disputed/retracted/
superseded Edge records are not serviceable. Lifecycle events are append-only
`relation_edge_event` records with `confirm | dispute | retract | supersede`;
they do not edit endpoint declarations.

Every Edge/event proposal has an immutable human-review floor. The unified
reserved-capability set is `relation_edge`, `explicit_edge`,
`relation_edge_event`, `explicit_edge_event`, and `edge_lifecycle`; any one of
them requires the human queue. Schemas cannot combine any reserved capability
with `auto_approvable`, and policy rules cannot auto-route reserved Edge kinds.
Human approval MUST reparse/compile/lint in the actual dedicated `edges.mem` or
`*.edges.mem` target context.

Legacy node relations remain supported. A duplicate legacy/explicit triple is
traversed once while retaining all origin ids. Legacy `supersedes` keeps 0.8
declaration-exclusion precedence; explicit `supersedes` is graph-only in Phase
6 and cannot weaken MUST/BLOCK. Migration never rewrites approved history.

MCP reuses the existing 11 tools: `memory_propose`, `memory_list`,
`memory_explain`, and `memory_trace`. No new Edge MCP scope or tool is part of
the contract.

Authority limitation: Source remains the runtime authority. Review/audit state
does not participate in `CompiledWorkspace`, `ResolvedView`, graph authority,
or access authorization, and direct active Source writes can bypass proposal
review. Phase 6 is only a **Source-authority + review-gated workflow contract**,
not a non-bypassable reviewed authorization guarantee. The normative risks
and rollback rules are in
[DESIGN_explicit_edges_phase6.md](DESIGN_explicit_edges_phase6.md).
