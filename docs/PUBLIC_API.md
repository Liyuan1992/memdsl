# memdsl Public Python API

Release baseline is memdsl `0.11.0`, 2026-12-22. This release adds optional
review indexes, consistency checks and helpers for recovering an interrupted
import. Scoped reads, private drafts and fingerprint-bound manual review
remain available. The opt-in Edge extension remains experimental.

Stable 0.8 contracts include Source authority and review-gated writes,
`CompiledWorkspace` / `compile_workspace`, the v1 compatibility/authority
surfaces, Catalog v1, Trace v1, indexed query/search trace, report diagnostics,
workspace v2, exact `use`, `dialect_mapping`, `ViewContext`/`ResolvedView`, and
explicit opt-in v2 read schemas. Map v1 remains supported throughout the 0.8
line and will not be reconsidered for removal before 1.0. There is no separate
0.7.0 release.

Quarantine/strict rollout quality, dialect-candidate learning, and
host-attested principal integration remain experimental and opt-in; their
authorization, completeness, authority, and repair safety invariants remain
normative. `CompiledWorkspace` is a public rebuildable handle, but cache/index
layout details, compiler contract strings, complexity constants, and synthetic
timing are not public API or performance SLAs.

The `0.9.0` workspace-v3 explicit Edge surface is experimental. Automatic
dialect learning, automatic Edge candidate generation, inferred authoritative
edges, stable Edge promotion, and Phase 7 cold-history/incremental compilation
are planned rather than shipped. Host extraction, sanitization, private schema,
policy, sample, and runtime-adapter behavior is excluded from the package
contract and is not a memdsl release gate. See
[the release-scope matrix](RELEASE_SCOPE_PHASE6.md).

The dependency-free core API supports Python 3.9+. The optional
`memdsl[mcp]` extra and `memdsl-mcp` server require Python 3.10+ because
`mcp>=1.2` does. In-process Python 3.9 hosts can use every API documented
below except the MCP SDK/server surface.

### Opt-in task and rule applicability

`memdsl.applicability` adds a separate experimental read path. A host can
describe work by domain, action and object, or explicitly provide its reviewed
intent decision. A catalog maps these activities to existing rule IDs and,
optionally, supporting memory IDs. The source workspace and its resolved view
determine what the caller can read and which constraints have authority.
The existing `check_compliance` and `memdsl check` defaults retain their
lexical selection and deterministic guard semantics.

| Question | Input | Result |
| --- | --- | --- |
| What is the task? | Task text, catalog vocabulary, optional observed task context or reviewed host decision | Confirmed and possible intents, uncertainty, origin of the decision |
| What applies? | Confirmed intents, scoped source IDs, access-aware view and global rules | Selected constraints, supporting memories, possible rules and reasons |
| What does execution decide? | Confirmed eligible rules, candidate text and asserted exceptions | Per-rule guard results, applied exceptions and a reproducible verdict |

```python
import json
from pathlib import Path
from memdsl import compile_workspace, resolve_view
from memdsl.applicability import TaskIntent, check_applicability
from memdsl.compliance import execute_confirmed_constraints

folder = Path("examples/semantic-check")
catalog = json.loads((folder / "catalog.json").read_text(encoding="utf-8"))
view = resolve_view(compile_workspace(str(folder / "memory.mem")))
task = "Prepare an admission pass."
candidate = "Evening show."
result = check_applicability(
    view, task, candidate, catalog=catalog,
    intent=TaskIntent(domain="boxoffice", action="issue", object="admission_pass"),
)
assert result["verdict"] == "block"
assert "boundary:pass.seat" in result["selected_ids"]

# A host with confirmed source IDs can enter the guard stage directly.
execution = execute_confirmed_constraints(
    view, task, candidate, constraint_ids=["boundary:pass.seat"],
    asserted_exceptions=["standing-event"],
)
assert execution.verdict == "allow"
```

The opt-in CLI reads the same local catalog. An optional UTF-8 JSON context
file accepts `domain`, `action` and `object`. The CLI uses exit codes 0 for
allow, 1 for block, and 2 for review or an invalid request.

```console
memdsl check examples/semantic-check -t "Please issue an admission pass" -c "Evening show" --intent-catalog examples/semantic-check/catalog.json --json
```

The catalog is host-maintained metadata. Global obligations, lifecycle,
authorization, guards and permitted exceptions come from the source. Pass a
principal-bound `ResolvedView` when the host enforces read access. Submit
exception assertions separately from text. The deterministic executor requires
exact eligible rule IDs and applies all mandatory globals. Missing authority
can require review. A confirmed visible violation produces a block.

For optional semantic inference the host can submit a `TaskIntent` carrying
`confirmed_intent_ids`, `possible_intent_ids`, `uncertain`, `out_of_scope`
and a short `provenance` string. Keep the upstream decision and its model or
review version alongside the execution trace. The constraint executor does
not invoke a model. Replaying a recorded decision against the same source,
view, task, draft and exception assertions reproduces the guard result.
The [fictional labeled workspace](../examples/semantic-check/LABELS.md) and
[offline evaluator](../benchmarks/semantic_applicability.py) measure intent,
rule selection and execution separately.

To control inference cost, call `select_applicability(view, task, catalog=catalog,
intent=observations)` before sending any draft to the checker. Its
`needs_intent_resolution` field identifies ambiguity that a host can resolve.
An authority or catalog error requires repairing the source or obtaining an
authorized view. For an explicit host abstention pass `TaskIntent(uncertain=True)`.
For a verified unrelated task use `TaskIntent(out_of_scope=True)`. Both paths
still check mandatory source rules. Supporting `memory_ids` remain contextual
evidence with their original roles.

The local selector binds each action to its object when every part joined
by `and`, `以及` or `和` names both in the catalog. For example, `stamp card
and file slip` selects the two stated activities even when the catalog also
contains `stamp slip` and `file card`. A shared verb or object keeps the phrase
together. A conjunction inside a catalog alias belongs to the name. A separate
conjunction can still join two activities. An opening catalog domain followed
by a colon scopes those activities, and an item that names its own domain
uses that domain. For example, `museum: stamp card and library: file slip`
selects one activity in each domain.

The local selector recognizes explicit alternatives in a clause. For example,
`repair the case instead of stamping the card` excludes the latter activity.
With `repair the case or stamp the card`, distinct recognized activities stay
possible until the host resolves the choice. A visible constraint required by
every recognized alternative can already run. The trace records
`task:all_alternatives` for such a constraint. The interpreter also recognizes
the Chinese choice markers `或者` and `还是`. These patterns cover a limited
fragment of natural language. A host can supply the intended activity when
the task needs context.

For a recognized conditional, the offline selector treats the predicate as
unknown. In `seal the card; if the parcel arrives, wrap the parcel`, sealing
is confirmed and wrapping remains possible. With an explicit alternative,
the selector can confirm a rule shared by both branches even when the
activity itself is uncertain. A host that observes the predicate can record
its resolved activity choice for deterministic replay.

The selector also treats an unobserved `unless` condition as unresolved.
Within one task, an explicit correction can withdraw a previously requested
activity. For an explicitly named withdrawal, the action and object must
identify a single catalog activity that was part of an earlier instruction.
A replacement such as `and stamp the tile instead` must itself resolve.
Another activity that still requires the same rule keeps that rule
applicable. A catalog activity such as `cancel booking` can itself be the
requested work. Hosts can record an interpretation when a correction depends
on an earlier conversation.

Hosts that can enumerate feasible combinations of activities can import
`record_worlds` and `check_record` from `memdsl.applicability`. For example, if
either folding or stamping a tile requires the same seal rule, that rule
applies even while the activity is undecided. Use `record_worlds` with a
resolved view, the task, the catalog, a list of feasible activity lists,
and a provenance label. An empty list inside the alternatives represents a
possible outcome with no activity. Pass the resulting record to `check_record`
with the same view, task and catalog and the candidate text, or save it as
JSON for `memdsl check --intent-catalog catalog.json --intent-decision record.json`.
The `memdsl.feasible_activities.v2` record binds the original observations
and the complete list of combinations. Each check returns authorized
background memories required in every combination and enforces the shared
rules. A memory specific to one alternative requires further confirmation.
Use an object such as `{"activities": ["fold"], "outside": true}` for an
outcome that combines catalog work with a separate request outside the
catalog. The record preserves that association. Source guards continue to
apply to the catalog activities and any mandatory global constraints.
The [original host example](../examples/semantic-check/host_worlds.py)
still creates `host.feasible_activities.v1` records. Both entry points
replay that format with its original rule and memory semantics.

A host with ordered, scoped observations can bind them before projecting the
surviving activities. Each inner list contains one feasible history in time
order. The host attests that these alternatives are complete.

```python
from memdsl.applicability import record_ordered_activities

record = record_ordered_activities(view, task, catalog=catalog, complete=True,
    provenance="reviewed task form", histories=[[
        {"scope": "paper", "request": "fold"},
        {"scope": "ink", "request": "mark"},
        {"scope": "ink", "request": "wash"},
        {"withdraw_first": "ink"},
    ]])
```

This record retains folding and washing. Repeated requests occupy separate
positions. Scope IDs compare exactly. The host supplies the scope of the
requested work, including for work outside its current directory. A withdrawal
with JSON `null` as its target explicitly addresses the first occurrence across
all scopes. A known operation outside the catalog can occupy a position as
`{"scope": "ink", "outside": true}`. If its catalog membership is unknown,
supply the feasible alternatives or request review. An unmatched withdrawal
or an incomplete set of histories raises `ValueError`. A complete history
with no surviving work attests no activity and still evaluates mandatory
global rules. Use `check_record` or `memdsl check --intent-decision` for replay.
The record binds every event, including canceled ones, to the task, catalog,
observations and read view. The host authenticates the source of these events.

A host that confirms all requested work was withdrawn can explicitly attest
that disposition using the same record and replay interfaces.

```python
from memdsl.applicability import CONFIRMED_NO_ACTIVITY_VERSION, record_worlds

record = record_worlds(view, task, catalog=catalog, worlds=[[]],
                       provenance="confirmed change request",
                       schema_version=CONFIRMED_NO_ACTIVITY_VERSION)
```

The `memdsl.confirmed_no_activity.v1` record accepts one empty world with
`outside=false`. It binds the task, view, catalog, observations and provenance.
The intent is resolved with no activities. Global and independently applicable
constraints still run, and unavailable source constraints still require review.
A plain empty v2 world retains an unclear intent. A solely external task
uses an empty world with `outside=true`. An unresolved choice between an empty
world and an activity retains both alternatives in the ordinary v2 record.

The result exposes `intent_status`, `applicability_status`, `execution_status`
and the final `verdict` separately. The trace records the source fingerprint,
view, catalog hash, input hashes, selection reasons and host provenance.
Retain the original authorized inputs in the host if an exact replay is needed.

The CLI accepts a recorded host interpretation through `--intent-decision FILE`
alongside `--intent-catalog`. The host decides the activity before seeing a
candidate. Bind its decision to the original task, catalog, observations and
resolved view when recording it.

```python
import json
from pathlib import Path
from memdsl import compile_workspace, resolve_view
from memdsl.applicability import TaskIntent, intent_request_id

workspace = Path("examples/semantic-check")
view = resolve_view(compile_workspace(str(workspace / "memory.mem")))
catalog = json.loads((workspace / "catalog.json").read_text(encoding="utf-8"))
task = "Prepare the document our usher will tear at the door."
observations = TaskIntent()
record = {
    "schema_version": "memdsl.intent_decision.v1",
    "request_id": intent_request_id(view, task, catalog=catalog, observations=observations),
    "decision": {"confirmed_intent_ids": ["boxoffice.issue_pass"], "provenance": "manual-review"},
}
Path("decision.json").write_text(json.dumps(record), encoding="utf-8")
```

```console
memdsl check examples/semantic-check/memory.mem -t "Prepare the document our usher will tear at the door." -c "Admit one" --intent-catalog examples/semantic-check/catalog.json --intent-decision decision.json --json
```

This example returns `block` and exit code 1 because the proposed pass lacks
`SEAT`. A record can contain confirmed or possible activity IDs, an explicit
out-of-scope or uncertain disposition, and the host provenance. Pass the
recorded observations again with `--intent-context` and the same subject or
scope flags if used. SDK hosts can call `replay_intent` with the record before
`check_applicability`. A different task, catalog, observed context or view
requires a new decision. The digest detects mismatches. Hosts control who can
supply a decision file. Each draft and its separately asserted exceptions go
through the normal deterministic executor.

### Model-hosted queries over MCP

Start the built-in server with `memdsl-mcp -w examples/alex --scopes read:summary,read:search`.
In a model host, call `memory_catalog(limit=8)`, then `memory_query(query="Aurora multi-device storage")`.
Read the returned declaration with `memory_explain(id="decision:aurora.db_postgres_migration")`
and check its status, scope and evidence before citing it. If the first query misses,
use the returned vocabulary, or browse with `memory_list` and explain the relevant IDs.
Check the final draft using `memory_check(task=original_task, candidate=final_text)`.
This MCP tool uses the default rule selector.

The built-in server advertises catalog, query, list, explain, trace and check as
read-only operations on the configured workspace when the MCP SDK supports tool
annotations. Clients still apply their own authorization policy and the server
enforces scopes on every call. Injected service implementations can have custom
effects and receive no such hints.

#### Reuse a strong host's activity decision

For a dedicated, trusted host, configure a public activity catalog and grant
the `host:intent` and `read:search` scopes when starting the server:

```console
memdsl-mcp -w examples/semantic-check --scopes read:summary,read:search,host:intent --client playhouse-host --intent-catalog examples/semantic-check/catalog.json
```

1. Call `memory_bind_intent(task=original_task)`. The reply includes a
   `request_id` and the activity IDs whose mapped declarations this view can read.
   For unfamiliar IDs, set `include_descriptions=true` in this options call.
   The additional `activities` list follows the same ID order and gives each
   visible activity's catalog-defined `id`, `domain`, `action` and `object`.
2. Before drafting, interpret the task. Call `memory_bind_intent` again with
   the original task, the returned `request_id` and, for example,
   `worlds=[["boxoffice.count_sales"]]`. Each inner list describes a complete
   feasible interpretation. Use separate lists for alternatives. Plain
   `worlds=[[]]` leaves intent unresolved. Set `no_activity=true` with
   `worlds=[[]]` only if the host confirms the whole order was withdrawn.
3. Pass the returned `record` unchanged to `memory_check_record(task=original_task,
   candidate=draft, record=record)` for each draft. The reply includes the verdict
   in `status` and the SDK's selection, execution and trace in `applicability`.
   An invalid or stale record has `ok=false` and cannot approve a draft.

The deployment loads its catalog at startup and supplies the host identity.
Activity names are host-provided public vocabulary. Source rules and access
rights come from the current workspace. The caller supplies activity choices
only. Source-global constraints still run, and an unavailable constraint can
require review. Host decisions do not grant exceptions. The request digest binds
the task, catalog, observations and view. It is a consistency check; use
transport isolation or authentication to restrict who can make host decisions.
Both optional MCP tools operate without persistent writes, and appear only
when the configured service has the required catalog and scopes.

### Candidate memories for host review

`memdsl candidates examples/alex -q "write a public blog post" --json` suggests
up to eight active, readable memory IDs by default. Use `--limit N` or the
SDK keyword `limit=N` to change the number of candidates available for host
review. A limit of zero returns an empty list. Optional `--project` context can
adjust their order. Each suggestion requires a match in the task itself.
The default `anchored` ranking requires a rare task term and applies score
cutoffs. Use `--ranking bm25` or `ranking="bm25"` to rank all positive
task matches by the same field-weighted BM25 score up to the requested limit.
Reviewing this wider list can recover relevant memories and add irrelevant ones.
The two-field sparse index uses words and character n-grams in the name,
claim, title and metadata. It builds entirely on the local machine.

```python
from memdsl import compile_workspace, resolve_view
from memdsl.candidates import CandidateIndex

view = resolve_view(compile_workspace("examples/alex"))
index = CandidateIndex(view)
hits = index.suggest("write a public blog post", view=view)
```

Reuse the index for queries against the same authorized source snapshot and
view. Rebuild it after source, time or permission changes. Scores express
textual relevance. A host reviews the candidates' meaning and scope before
confirming applicable IDs. Increasing the limit preserves the previous result
as a prefix for the same view and task. The lexical eligibility and score
thresholds can still omit relevant memories expressed in different terms.
Use the normal source-based check for mandatory rules even
when this list is empty.

When the host specifically needs guidance, pass `runtime_role="guidance"`
to `suggest`, or use `memdsl candidates --runtime-role guidance`. The
role filter runs before the score cutoff and result limit. Scoring uses
the same authorized corpus. Other roles still participate in ordinary queries.

To search a host-verified subset of the view, construct
`CandidateIndex(view, candidate_ids=eligible_ids)`. Only visible, eligible
members of that subset contribute to corpus statistics and candidate scores.
An empty iterable builds an empty index. Unknown or unauthorized IDs grant
no access. The host owns the evidence for membership, such as the date when
a source record became available. Rebuild the index when that evidence changes.
The CLI accepts a repeated `--candidate-id` for an explicit list of members.

When all recognized alternatives for a task require the same visible
supporting memory, local selection includes that memory in `memory_ids`
even if the particular activity is unresolved. A branch with no matching
activity supplies no such guarantee.

After the host reviews supporting memories, pass their canonical IDs to
`select_applicability` with `TaskIntent(confirmed_memory_ids=reviewed_ids)`.
The selector checks each ID against the same authorized view and exposes
eligible supporting records in `memory_ids`. For example, a host reviewing
Aurora's migration notes can confirm `decision:aurora.db_postgres_migration`
from the fictional Alex workspace. Hard-rule IDs belong in
`confirmed_rule_ids` and run through the deterministic compliance check.

Import stable entry points from the package root:

```python
from memdsl import (
    AUTO_APPROVABLE_CAPABILITY,
    CATALOG_SCHEMA,
    CATALOG_SCHEMA_V2,
    CHECK_SCHEMA,
    ENFORCEMENT_TABLE,
    EVIDENCE_PACK_SCHEMA,
    EXPLAIN_SCHEMA,
    LIST_SCHEMA,
    POLICY_VERSION,
    QUERY_SCHEMA,
    RESOLVED_EVIDENCE_PACK_SCHEMA,
    RESOLVED_VIEW_SCHEMA,
    AuditLogError,
    CatalogCursorError,
    CompiledWorkspace,
    CompliancePack,
    Declaration,
    EvidencePack,
    EvidenceVerification,
    ParseError,
    PolicyError,
    PolicyRule,
    Proposal,
    ProposalContext,
    ReviewPolicy,
    ReviewStore,
    ResolvedCursorError,
    ResolvedView,
    RoutingAssessment,
    RoutingDecision,
    SchemaError,
    TypeDescriptor,
    TypeRegistry,
    TRACE_SCHEMA,
    TRACE_SCHEMA_V2,
    TraceAnchorError,
    TraceCursorError,
    ValidationResult,
    ViewContext,
    Workspace,
    build_evidence_pack,
    build_resolved_check,
    build_resolved_evidence_pack,
    build_resolved_explain,
    build_resolved_list,
    build_resolved_query,
    build_memory_catalog,
    build_memory_map,
    compile_workspace,
    check_compliance,
    declaration_content_hash,
    lint,
    load_policy,
    parse_file,
    parse_text,
    proposal_review_metadata,
    record_post_review,
    render_memory_map_text,
    review_digest,
    review_stats,
    resolve_view,
    staging_dir_for,
    trace_memory,
    verify_workspace_file_quote,
    workspace_fingerprint,
    workspace_vocabulary,
)
```

## Read path

### Workspace audit and retrieval evaluation

The following calls are available on the development branch. Run the example
from the source tree with the package installed.

```python
from memdsl import Workspace, audit_workspace, declaration_impact, evaluate_retrieval

demo = Workspace.load(["examples/retrieval"])
summary = audit_workspace(demo, scope="gallery")
impact = declaration_impact(demo, "fact:dock_old")
results = evaluate_retrieval(demo, "examples/retrieval/cases.jsonl")
assert results["ok"]
```

* `memdsl audit PATH [--scope NAME] --json` counts readable source records,
  source statuses and effective lanes separately. Coverage counts authoritative
  records only. The optional source-reference count checks for a nonempty
  `evidence.source_ref` or `evidence.source_refs`. It cannot verify provenance.
  A missing subject or date can be intentional. Links count visible resolved
  references from current declarations, including references into history.
  Live conflicts count distinct pairs. Explicit experimental Edges have a
  separate count and never change authority. A read blocked by the compiler
  returns only the failure header. An empty report does not prove absence.
* `memdsl explain PATH ID --impact` and `memory_explain(id=ID, impact=True)`
  return the source status, effective lane, readable current successors,
  direct active conflicts, inactive premises and transitive current dependents.
  Depth is the shortest number of `depends_on` steps. A review suggestion
  leaves every stored reference untouched. Check `truncated` and retry with
  a higher byte budget for long chains. Hidden intermediates stop traversal.
* `memdsl eval retrieval PATH --cases CASES.jsonl [--json]` resolves one view
  for the whole suite. Each line has a unique `id`, a `query`, optional
  `scope`, `types`, `subject`, `limit`, and a nonempty `expect` object.
  Allowed expectations are a `status`, required ids by lane (`must`, `should`,
  `context`, `provisional`), and `forbid` across those four lanes. Unlabelled
  hits are ungraded. The CLI exits with 0 for pass, 1 for failed assertions
  and 2 for malformed input. This checks retrieval before MCP byte fitting.

```json
{"id":"gallery","query":"shipment","scope":"gallery","limit":1,"expect":{"context":["fact:frames"],"must":["boundary:privacy"],"forbid":["fact:archives"]}}
```

Use `scope` with `build_evidence_pack`, `build_resolved_evidence_pack`,
`build_memory_catalog`, or the MCP query, catalog and list tools. CLI query
and catalog accept `--scope`. Omission keeps the broad search. Blank strings
and surrounding whitespace are errors. Ordinary query hits, including
provisional leads, are selected within the literal scope **before** ranking.
Applicable global and local hard rules have their own lane. Readable linked
dependencies and review hints can cross scope boundaries. View totals describe
the entire readable workspace. Scope selects a task and grants no access.
Always check applicable constraints separately before acting.

On an exact-scope miss, two or more distinct query terms in an earlier
claim can locate its current revision. This requires a readable, unexpired
linear chain of active source records sharing the type, subject and scope.
Only a unique current assertion or guidance item can be returned through
this route, and it must pass the caller's filters. The trace records
`via_revision` with that current id. No old statement is returned, and no
constraint is derived from historical wording. A zero query limit leaves
the scoped MUST lane available and disables this fallback.

The lexical executor cannot infer arbitrary paraphrases. If a result only
shares a topic word, a host can retry with alternative object and action
terms while keeping the same scope. Judge the returned evidence against
the original question. Track first-pass hits and host retries separately.

The list cursor is bound to source, view and filters. Follow `next_cursor`
until empty. Restart after a source change. Budgets apply to compact UTF-8
JSON (1,024 to 1,048,576 bytes). If even a single complete item cannot fit,
increase the budget. A shortened compliance result retains a known block.
If the explanation cannot fit for any other verdict, callers must obtain a
complete evaluation before proceeding. In v1 CLI mode, explicitly requesting
a byte limit also bounds plain text. Without it the original text is retained.

Opted-in strict and quarantine workspaces now use the resolved view even
through Python's ordinary query and compliance entry points. Use Catalog in
these modes. The v1 map is unavailable. Expiration never resurrects a retired
predecessor. An applicable hard rule left without an effective successor or
with an unusable premise requires review unless a definite violation blocks.
Report mode retains its original date handling. Choose an enforced workspace
for time-sensitive decisions and trusted-principal access control.

The file-backed MCP service may reuse parsed syntax for unchanged files
within the same service instance (up to 1,024 files and 16 MiB of UTF-8
source). Object memory can exceed the source byte count. Every source change
still rebuilds the complete semantic indexes and invalidates old views.

### Report-mode query

```python
workspace = Workspace.load(["memory"])
diagnostics = lint(workspace)
pack = build_evidence_pack(workspace, "project release rules")
payload = pack.as_dict()

assert payload["schema_version"] == "memdsl.evidence_pack.v1"
active_context = payload["context"]
candidate_hits = payload["provisional"]
```

The report-mode schema id remains `memdsl.evidence_pack.v1`. The `provisional` field
introduced in 0.6 remains additive. Only active declarations enter `must`, `should`,
`context`, and `missing`; scored non-active searchable hits enter
`provisional` with `score`, `matched_terms`, `status`,
`runtime_role`, and lifecycle.

Candidate symbols cannot affect alias resolution, and candidate constraints
cannot enter MUST or deterministic compliance. Candidate, retracted, and
archived declarations also cannot use `supersedes` to hide an active target.
The v1-compatible read functions share one narrow authority resolver: full ids match
exactly, bare references must be unique, and only an active source relation can
exclude the resolved target. Active `supersedes`/`revision_of` cycle edges do
not apply exclusion authority; cycle participants remain visible and lint
reports `revision_cycle`. A report-mode fork never selects one successor.

Malformed lifecycle or evidence fields produce `Declaration.status == "invalid"`.
Inspect `lint(workspace)` for the cause. Report mode excludes these records.
Enforced views quarantine readable ones.

Both pack versions may include `review_hints`. Each entry contains a
`code`, an `id` and `related_ids`. Inspect `conflict_outside_selection`,
`supersedes_fork` and `inactive_dependency` before relying on a hit. The
`conflicts` list still requires two selected endpoints.

Serialized packs also expose `search_trace` so a miss carries enough
information to retry instead of looking like absence. Version 0.8 additively adds
the report-only `view_id`/`source_fingerprint`, `indexes_used`, exact lexical
candidate-pool counts, permission-safe `quarantined_matches`, bounded
`vocabulary_suggestions`, deterministic `retry_queries`, and `truncated`.
The legacy trace fields and EvidencePack authority layers are unchanged.

MCP `memory_query` enforces `max_bytes` on v1 and v2. For `completeness="partial"`,
inspect the structured pack. Evidence, `rendered_text`, vocabulary or some
hits may be absent. A `budget_limited` response has no pack. Increase the
byte limit or narrow the query. Low-level Python packs have no byte limit.

Vocabulary suggestions are lexical hints only. They use active symbols and
unrestricted vocabulary, never write aliases, never route through candidate
symbols, and do not auto-retry an ambiguous phrase.

Version 0.8 preserves `Document.uses` through `Workspace` and the internal
compiler. No-manifest and `memdsl.workspace.v1` workspaces keep legacy global
linking. `memdsl.workspace.v2` explicitly selects `report` or `strict` under
`linking.visibility`; v1 rejects an in-place `linking` field. Use targets are
exact module names or exact active symbol declaration names. Module/symbol
collisions, multiple matching symbols, wildcards, and missing targets fail
loud without an implicit precedence rule.

Report mode preserves global relation/subject/dialect linking and adds
diagnostics. Strict linking removes unimported relation edges and
subject/dialect routing effects. Quarantine is a separate workspace-v2 opt-in under
`enforcement.mode`; strict linking does not imply strict enforcement.
`Workspace.schema_version`, `Workspace.linking_visibility`,
`Workspace.enforcement_mode`, and MCP status fields expose the selected source
contract. `CompiledWorkspace` is public as a rebuildable compilation handle;
its container and index layout is not a serialized compatibility contract.

Workspace-owned dialect types opt in with the generic `dialect_mapping`
capability. Only active, unrestricted, valid, unambiguous positive mappings to
one active, unrestricted, visible symbol extend alias routing. Candidate,
pending, restricted, ambiguous, and negative mappings do not route. A unique
no-match suggestion may add a structured `dialect_candidate` template to
search trace; it never writes Source and still requires evidence plus the
existing proposal/review/approval lane.

`lint(workspace)` also reports deterministic compiler/link codes:
`ambiguous_relation_target`, `relation_target_kind_mismatch`,
`unknown_relation`, `revision_cycle`, and `supersedes_fork`, while dangling
targets retain the existing `unresolved_symbol` code. Codes are stable; message
wording is not a parsing contract. `supersedes_fork` is a report-mode warning;
the other new structural diagnostics are errors.

Version 0.8 additionally reports `unresolved_use_target`, `ambiguous_use_target`,
`unsupported_use_wildcard`, `visibility_violation`,
`multiple_module_statements`, `invalid_dialect_mapping`,
`ambiguous_dialect_mapping`, and `unsupported_dialect_polarity`. Use and
visibility diagnostics are warnings in v2 report mode and errors in strict
mode where applicable. Ambiguous dialect mappings are warnings but never route;
invalid or unsupported-polarity mappings are errors.

Version 0.8 exports `CompiledWorkspace`, `compile_workspace()`, `ViewContext`,
`ResolvedView`, `resolve_view()`, `RESOLVED_VIEW_SCHEMA`, and the immutable
`ENFORCEMENT_TABLE` to package-root public API. Callers may still pass
`Workspace` directly to `resolve_view()`.

### Opt-in resolved read path

Workspace v2 may add an independent read-enforcement mode:

```json
{
  "schema_version": "memdsl.workspace.v2",
  "schemas": [],
  "linking": {"visibility": "report"},
  "enforcement": {"mode": "quarantine"}
}
```

Omitting `enforcement`, or selecting `report`, keeps the v1 read surfaces and
authority behavior. `quarantine` and `strict` are explicit opt-ins; a v1
manifest that declares `enforcement` fails closed.

```python
workspace = Workspace.load(["memory"])
view = resolve_view(workspace)

assert view.context.enforcement_mode == "quarantine"
assert view.envelope()["schema_version"] == RESOLVED_VIEW_SCHEMA

query = build_resolved_query(view, "project release rules")
listed = build_resolved_list(view, limit=20, max_bytes=8192)
explained = build_resolved_explain(view, "decision:release.window")
checked = build_resolved_check(
    view,
    "publish the package",
    "upload the candidate artifacts",
)

assert query["schema_version"] == QUERY_SCHEMA
assert listed["schema_version"] == LIST_SCHEMA
assert explained["schema_version"] == EXPLAIN_SCHEMA
assert checked["schema_version"] == CHECK_SCHEMA
```

The ResolvedView lanes are:

- `authoritative`: active, readable, structurally safe declarations;
- `provisional`: readable non-active declarations with no authority;
- `quarantined`: readable Source that cannot safely serve because of a local,
  family, file, or workspace diagnostic;
- `excluded`: expired or superseded declarations and other explicit
  non-serving states.

The v2 query status vocabulary distinguishes `ok`, `no_match`,
`provisional_only`, `quarantined`, `unauthorized`, `compiler_error`, and
`budget_limited`. List pagination additionally distinguishes `invalid_cursor`,
`cursor_mismatch`, and `cursor_stale`; explain/Trace can return explicit
`quarantined`, `excluded`, or `unauthorized` results. Clients must inspect
`status` and `completeness` rather than treating every empty item array as
absence.

`build_resolved_evidence_pack()` is the low-level
`RESOLVED_EVIDENCE_PACK_SCHEMA = "memdsl.evidence_pack.v2"` projection.
For service code, prefer `build_resolved_query()` because it supplies the
outer status/completeness/budget envelope. `build_resolved_check()` returns
`needs_review` whenever a potentially applicable constraint is unreadable,
quarantined, or hidden by a workspace-blocking compiler error; it never turns
an incomplete authority set into `allow`.

If MCP `memory_check` reports `coverage="no_constraints_evaluated"`, the
`allow` verdict carries no authorization. Verify `subject` and `scope` and
repeat the check.

`ENFORCEMENT_TABLE` freezes diagnostic scope independently from severity.
Duplicate full identity is workspace-blocking. Only active revision cycles
quarantine their members. An unresolved fork quarantines direct successors
in `quarantine` mode and the target plus direct successors in `strict` mode.
After a valid join, `view.diagnostics` reports `resolved_supersedes_fork`
while `lint(workspace)` retains the original warning. Use/multiple-module failures
quarantine the source file. Relation, subject, dialect, type, guard, access,
and date errors are declaration-local where possible. Ordinary health
warnings remain report-only.

## Navigation path

```python
catalog = build_memory_catalog(
    workspace,
    module="projects.aurora",
    types=["decision", "state"],
    statuses=["active"],
    limit=20,
    max_bytes=8192,
    representation="structured",
)
assert catalog["schema_version"] == CATALOG_SCHEMA

while catalog["next_cursor"]:
    catalog = build_memory_catalog(
        workspace,
        module="projects.aurora",
        types=["decision", "state"],
        statuses=["active"],
        limit=20,
        max_bytes=8192,
        cursor=catalog["next_cursor"],
        representation="structured",
    )

map_data = build_memory_map(workspace)
text = render_memory_map_text(map_data)
vocab = workspace_vocabulary(workspace)

trace = trace_memory(
    workspace,
    ["decision:aurora.pricing_free_tier"],
    direction="both",
    relations=["supports", "revision_of"],
    max_depth=2,
    max_nodes=20,
    max_edges=40,
    max_bytes=8192,
)
assert trace["schema_version"] == TRACE_SCHEMA
```

`build_memory_catalog()` is the 0.8 bounded navigation API. It returns
module summaries rather than declarations, supports module/type/subject/status
filters, and enforces both item and canonical compact UTF-8 JSON byte budgets.
The default is 20 items / 8192 bytes. Use `representation="structured"` for
`items`, or `representation="text"` for `rendered_text`; the two forms are not
duplicated in one payload.

Catalog cursors are opaque. Reuse them only with the same filters, order, and
representation. `CatalogCursorError.code` is `invalid_cursor`,
`cursor_mismatch`, or `cursor_stale`; stale means the source fingerprint or
view id changed and pagination must restart. Passing a report View preserves
`memdsl.catalog.v1`; passing an enforced ResolvedView returns
`memdsl.catalog.v2` (`CATALOG_SCHEMA_V2`) with quarantine-aware counts and
metadata. The public `CompiledWorkspace` handle remains rebuildable; its
individual index containers remain implementation details.

The map is a navigation projection. It includes the shared current service set
after lifecycle-safe supersede exclusion and makes lifecycle status explicit;
candidate entries are provisional, not active authority. `workspace_vocabulary`
uses the same set and now exposes total/truncated metadata when its compatibility
slice is actually incomplete. Items carry no evidence and claims are truncated,
so neither Map nor Catalog is a citation source. Map v1 remains available for
existing clients and is not changed into Catalog.

`trace_memory()` is the 0.8 bounded graph-navigation API. It emits a
deterministic BFS tree plus explicit back/cycle/cross edges and supports
incoming, outgoing, or bidirectional traversal, exact relation filters,
depth/node/edge/byte budgets, stateless pagination, and opt-in provisional
visibility. Defaults are depth 3, 20 nodes, 40 edges, and 8192 canonical compact
UTF-8 JSON bytes. `TraceCursorError.code` is `invalid_cursor`,
`cursor_mismatch`, or `cursor_stale`; `TraceAnchorError.code` distinguishes
missing, ambiguous, unauthorized, and non-serviceable anchors. Trace omits
declarations with non-empty access policy in v1 and never represents graph
connectivity as proof. `CompiledWorkspace`, `ViewContext`, and `ResolvedView`
are not serialized graph nodes. Passing an enforced ResolvedView selects
`memdsl.trace.v2` (`TRACE_SCHEMA_V2`) and applies the same authorization and
quarantine gate before traversal.

Map remains a v1 compatibility projection. It cannot express explicit v2
authority lanes, so CLI/MCP Map returns `status: unsupported_view` for an
enforced workspace instead of silently projecting quarantined content as
ordinary memory. Use Catalog, query, list, explain, or Trace for enforced
reads.

## Governed write path

`ReviewStore.create()` remains the compatibility propose-only entry point:

```python
paths = ["memory"]
workspace = Workspace.load(paths)
store = ReviewStore(staging_dir_for(paths))

queued = store.create(
    workspace,
    proposal_source,
    client="host-display-name",
)
```

For policy routing, use `submit()` with authoritative paths:

```python
policy = load_policy(store.staging_dir, registry=workspace.registry)
assert policy is not None
context = ProposalContext(client_id="mcp-client")

result = store.submit(
    paths,
    proposal_source,
    reason="captured from a verified workspace document",
    policy=policy,
    context=context,
    write_auto_granted=True,
)

assert result["status"] in {
    "pending_review",
    "auto_approved",
    "no_op",
    "invalid",
}
```

`ProposalContext.client_id` is host-authenticated identity. Proposal source,
proposal headers, and tool arguments cannot set it. If the context has no
evidence attestation, `submit()` uses the built-in
`workspace_file_quote` verifier against the authoritative workspace paths.
The declaration's `evidence.source` must resolve to a non-symlink UTF-8 file
inside a workspace root and its `evidence.quote` must occur exactly.

Automatic approval additionally requires:

- a valid `memdsl.policy.v1` policy;
- host `write:auto` authority;
- an exact-kind rule and trusted client;
- a candidate assertion type with `auto_approvable`;
- narrow scope, zero warnings, verified evidence, and no high-risk fields;
- a positive, unexhausted daily limit and a non-sampled route.

With no policy, no `write:auto`, or any uncertainty, `submit()` stages the
proposal for a person and records a full route assessment. A valid policy
without `write:auto` is useful as shadow mode: `eligible_route` records
what the policy would have done.

`submit()` reloads and fingerprints authoritative paths before automatic
approval. Its policy target must be a non-symlink `.mem` file inside the
primary workspace root and outside `.memdsl`; the automatic path never uses
`force`.

Compatibility overload:

```python
result = store.submit(
    workspace,
    proposal_source,
    workspace_paths=paths,
    policy=policy,
    context=context,
    write_auto_granted=True,
)
```

The paths form is preferred because automatic approval must be able to reload
current source and schema state.

For manual review, bind the displayed proposal to its workspace and destination.

```python
from memdsl.review import review_fingerprint

reviewed_digest = review_fingerprint(paths, proposal, into)
```

After approval, pass `workspace_paths=paths` and
`expected_review_fingerprint=reviewed_digest` to `store.approve()` with the same
`into`. On `workspace_changed`, show the updated inputs for a new decision.
Combining this digest with the automatic approval argument
`expected_fingerprint` raises `ValueError`.

## In-process MCP host attestation and read principal

`MemdslMCPService` exposes two write-attestation callbacks plus host-owned
Version 0.8 read-principal inputs:

```python
from typing import Callable, Mapping, Optional, Sequence

from memdsl import EvidenceVerification, ProposalContext
from memdsl.mcp_service import MemdslMCPService


TRUSTED_SOURCES = {
    "ticket://fictional/42": "The fictional build is green.",
}


def context_factory(client_id: str) -> ProposalContext:
    # Authentication/configuration happened in the host, outside the MCP tool.
    if client_id != "mcp:fictional-collector":
        raise ValueError("unrecognized host client")
    return ProposalContext(client_id=client_id)


def evidence_verifier(
    evidence: Optional[Mapping[str, object]],
    workspace_paths: Sequence[str],
) -> EvidenceVerification:
    if not isinstance(evidence, Mapping):
        return EvidenceVerification.unverified("missing_evidence")
    source = evidence.get("source")
    quote = evidence.get("quote")
    content = TRUSTED_SOURCES.get(source) if isinstance(source, str) else None
    if not isinstance(quote, str) or content is None or quote not in content:
        return EvidenceVerification.unverified(
            "host_source_or_quote_not_verified",
            verifier="fictional_ticket_connector",
            evidence=evidence,
            source_content=content,
        )
    return EvidenceVerification.verified_content(
        verifier="fictional_ticket_connector",
        evidence=evidence,
        source_content=content,
    )


service = MemdslMCPService(
    ["memory"],
    scopes="read:summary,read:search,write:candidate,write:auto",
    client_name="mcp:fictional-collector",
    context_factory=context_factory,
    evidence_verifier=evidence_verifier,
    principal="fictional-user-42",
    principal_trusted=True,
    principal_roles=["developer"],
)
```

The public callable contracts are:

```python
EvidenceVerifier = Callable[
    [Optional[Mapping[str, object]], Sequence[str]],
    EvidenceVerification,
]
ProposalContextFactory = Callable[[str], ProposalContext]
```

The default `evidence_verifier` is `workspace_file_quote`.
`context_factory=None` creates a host-owned context from the configured
`client_name`. A missing verifier, exception, or return value that is not an
`EvidenceVerification` becomes an unverified proof and can only queue.
Likewise, an exception or invalid value from `context_factory` fails closed.

If a context factory returns a `ProposalContext` that already contains
`evidence_verification`, the service may use that attestation for routing, but
automatic approval still requires a matching `evidence_verifier` callback.
Inside the approval lock, memdsl reloads the authoritative workspace, parses
the fresh declaration, invokes the callback again, and requires `verified`,
`verifier`, `source_digest`, `quote_digest`, and `evidence_digest` to match the
routing attestation exactly. A missing or failing callback, an unverified or
invalid return value, or any digest change falls back to the human queue before
the target file is written. The default `workspace_file_quote` proof follows
the same two-pass rule.

The MCP `memory_propose` tool does not accept client identity, scopes,
`verified`, verifier ids, or any other attestation field. Tool callers cannot
select these injection points or promote proposal content into trusted
context; only the process that constructs `MemdslMCPService` can do so.

The same host-only boundary applies to v2 read authorization.
`principal`, `principal_trusted`, and `principal_roles` are constructor inputs,
not MCP tool arguments. In an enforced workspace, an untrusted or absent
principal cannot widen access. Filtering happens before counts, vocabulary,
diagnostics, graph traversal, and raw-file projection. A `.mem` file containing
any unreadable declaration is not served through `memdsl://file/{file_id}`;
the response does not expose the hidden id, path, or count. memdsl supplies
this deterministic policy gate but not an identity provider: the embedding
host is responsible for authenticating the principal and mapping roles.

## Policy helpers

```python
target = store.validate_policy_target(policy, paths)
fingerprint = workspace_fingerprint(paths, workspace=workspace)
declaration = workspace.by_id("example.observation:phase")
assert declaration is not None
proof = verify_workspace_file_quote(declaration.evidence, paths)
attested_context = context.with_evidence(proof)
assessment = policy.assess(
    declaration,
    warnings_count=0,
    context=attested_context,
    auto_approved_today=0,
    write_auto_granted=True,
)
```

`ReviewPolicy.assess()` is deterministic and returns a
`RoutingAssessment` with an `assessment_hash`, normalized
`content_hash`, rule, reason codes, input snapshot, tier, and optional sample
bucket. Policy rules can only narrow the built-in safety floor.

`load_policy()` returns `None` only when no policy file exists. Malformed
or unsafe configured policy raises `PolicyError`; callers must not silently
convert that error to ordinary queueing.

## Audit, digest, and statistics

```python
entries = store.audit_entries(strict=True)
metadata = proposal_review_metadata(entries)
digest = review_digest(entries)
stats = review_stats(entries)

post_review = record_post_review(
    store,
    result["proposal_id"],
    verdict="confirm",  # or "flag"
    reason="checked against the cited source",
)
```

`audit_entries(strict=True)` raises `AuditLogError` with a line number when
the append-only JSONL ledger is damaged. Reporting functions replay stored
route snapshots and do not use the current `TypeRegistry` to reinterpret
historical decisions.

For current verification, call `review_digest(entries, view=resolve_view(workspace))`
with a freshly loaded workspace. `revision_view_id` identifies the view.
For each flag, `revision_approved` records whether an approved successor
targets it. An unresolved legacy bare name can leave this value unknown.
`revision_resolved` requires matching source hashes and an approved
`supersedes` chain ending in one authoritative declaration.
`effective_superseding_proposal_ids` lists the verified direct corrections.
Audit-only replay returns `None` for `revision_resolved` and keeps the flag
in `revision_needed`. The CLI digest attempts verification when flags exist.

A post-review `flag` records a human quality result but does not edit source.
Correction requires a new schema-valid declaration proposal whose
`supersedes` relation points to the old declaration. Promotion and revision
use the same append-only mechanism, optionally adding `revision_of`. The new
declaration must be lifecycle `active` before its uniquely resolved
`supersedes` relation has authority; human approval does not silently rewrite
candidate lifecycle state or the old declaration's status.

ReviewStore does not create Git commits. Hosts may integrate Git, but atomic
approval, audit replay, and correction semantics do not depend on it.

## Compatibility promise

Patch releases in the 0.8 line will not remove these root exports or change
the authority meaning of EvidencePack layers. `provisional` and the indexed
search-trace metadata are additive to
`memdsl.evidence_pack.v1`; breaking serialized schema changes require a new
schema id. Trace uses separate `memdsl.trace.v1` / `memdsl.mcp.trace.v1`
schemas rather than changing Map/query/explain authority. The lifecycle-safe
supersede resolver is a correctness/security fix
to that existing authority promise: code that relied on candidate, retracted,
archived, ambiguous, duplicate, or wrongly prefixed supersedes hiding a target
was relying on unintended behavior.

CLI `--json` output is an additive machine-readable rendering of what the text
output already prints. `memdsl.lint.v1`, `memdsl.review.list.v1`,
`memdsl.review.show.v1`, and `memdsl.review.audit.v1` are new CLI envelopes;
they do not change any Python return value, MCP schema, exit code, or the
authority of the surfaces they describe.

Collection reads continue to preserve duplicate source occurrences for
diagnosis. A single-declaration explain request no longer resolves a duplicate
full id or ambiguous bare name to the first occurrence; CLI/Python text explain
reports ambiguity and MCP `memory_explain` returns `status: ambiguous`.

Workspace v2 does not change the Map, Catalog, EvidencePack, Trace, list,
explain, check, compliance, proposal, or audit schema ids. Workspace v2 is an
explicit new Source contract; v1/no-manifest workspaces remain in legacy mode.
Strict visibility is never inferred from the presence of `use` statements
alone.

Explicit v2 enforcement likewise leaves legacy, v1, and workspace-v2 report
clients on their existing schemas, authority, counts, and exit behavior. Only
an explicit workspace-v2 `enforcement.mode=quarantine|strict` selects
ResolvedView and the
new query/list/explain/check/Catalog/Trace v2 schemas. These v2 meanings are
not retrofitted into v1 fields. Rollback is changing enforcement to `report`;
Source, compiler diagnostics, proposals, review history, and audit history do
not need to be rewritten.

## Experimental 0.9 explicit Edge API

This section is additive and requires a `memdsl.workspace.v3` manifest with
`features.explicit_edges="experimental-v1"`. v1/v2 APIs and serialized
envelopes remain the frozen 0.8 contract.

Python exports:

```python
from memdsl import (
    EdgeLifecycleEvent,
    EdgeRelationDescriptor,
    ExplicitEdge,
    build_edge_transition_source,
    build_explicit_edge_catalog,
    confirm_edge_proposal,
    explain_explicit_edge,
    propose_edge_transition,
)
```

`ExplicitEdge.id` is canonical `relation_edge:<name>` for both
`relation_edge` and `explicit_edge` source spellings. Compiled Edge objects
separate `record_id`, `declared_by_id`, `source_id`, and `target_id`.

All built-in relation descriptors remain `experimental`. The anonymous first
human follow-up batch supplied sample support for `supports`, `depends_on`, and
`contradicts`, but did not validate `supersedes`; AI recommendation alone does
not promote it to stable. `related` is discovery-only and is not an
authoritative built-in relation.

`build_explicit_edge_catalog()` and `explain_explicit_edge()` accept a
workspace/compiled workspace or a `ResolvedView`. They apply record + source +
target readability before returning ids, counts, evidence, lifecycle events,
or source locations. Pending review files are never loaded.

`build_edge_transition_source()` creates one append-only confirm/dispute/
retract/supersede event. `propose_edge_transition()` queues it.
`confirm_edge_proposal()` is the human confirmation wrapper and requires an
`edges.mem` or `*.edges.mem` target; it revalidates in that final document's
module/use context. Calling generic `ReviewStore.approve()` for an Edge without
target-context validation returns `edge_target_context_required`.

CLI:

```console
memdsl edge list <workspace> [--include-inactive] [--relation NAME] [--json]
memdsl edge show <workspace> relation_edge:graph.alpha_supports_beta [--json]
memdsl edge propose <workspace> --source-file proposal.mem
memdsl edge confirm <workspace> <proposal-id> [--into edges.mem]
memdsl edge dispute|retract <workspace> <edge-id> --evidence-source X --evidence-quote Y
memdsl edge supersede <workspace> <edge-id> --replacement <edge-id> --evidence-source X --evidence-quote Y
```

MCP deliberately adds no tool or scope. Existing surfaces are reused:

- `memory_propose` queues Edge/event source and can never auto-approve it.
- `memory_list(kind="relation_edge")` returns a bounded readable Edge list.
- `memory_explain(id="relation_edge:...")` returns one readable Edge.
- `memory_trace` coalesces duplicate legacy/explicit triples and returns all
  origin ids/provenance on the experimental Trace envelope.

The review hard floor is enforced through one reserved-capability predicate for
`relation_edge`, `explicit_edge`, `relation_edge_event`,
`explicit_edge_event`, and `edge_lifecycle`. A schema combining any of those
with `auto_approvable` is invalid; a policy rule naming a reserved Edge kind is
invalid. Both Edge spellings and both event spellings therefore queue even when
a workspace policy and `write:auto` would otherwise select automatic approval.

Authority limitation: these APIs do not create a non-bypassable authorization
proof. Source remains authoritative, review/audit is not compiled into a grant
ledger, and direct filesystem writes can bypass the workflow. See
[DESIGN_explicit_edges_phase6.md](DESIGN_explicit_edges_phase6.md).

## Review and recovery

`memdsl review verify WORKSPACE --workers 4 --json` performs a read-only
inventory and returns `memdsl.review.verify.v1` on success. Use
`--staging DIRECTORY` when the review store is separate. The reports count
proposals, pending proposals, terminal decisions, audit entries and timestamp
differences. A nonzero exit means the check found no history or could not
complete. A changing store can require retrying on a stable snapshot.
There is no automatic repair, queue replay or approval.

```python
from pathlib import Path
from memdsl import ReviewStore
from memdsl.review_index import AuditIndex, ProposalInventory, verify_review

queue = ReviewStore(str(Path("sample") / ".memdsl"), indexed=True)
counts = verify_review(queue, workers=2)
if counts.proposals:
    pending = ProposalInventory().read(queue, workers=2)
    events = AuditIndex(queue.audit_path, require_existing=True).refresh()
    assert all(events.decision(row.id) is None for row in pending)
```

Run the example against a stationary copy. `verify_review` cross-checks
proposal and declaration identifiers, decision status, client and reason
fields and merge
destinations with the audit. It does not prove authorship or validate a
declaration against an independent source. Check evidence and access policy
before presenting content or accepting a proposal. Keep existing file and
transaction locks when integrating with a writer.

- `ReviewStore(..., indexed=True, validate_audit_line=callback)` enables a
  reusable append index. An optional callback receives a raw line and can raise
  `ValueError` to enforce additional constraints. `audited_decisions()`
  returns a detached decision mapping. Existing policy checks still apply.
- `AuditIndex.refresh()` rehashes the historical prefix and decodes new lines.
  Replacements, truncations, duplicate proposals, missing proposal events
  for decisions and ambiguous decisions fail closed. Refresh after any write.
  `first`, `decision` and `decisions` read the last valid snapshot. A failed
  refresh blocks lookups until another refresh succeeds.
- `ProposalInventory.read(store, status="pending", workers=1)` rereads every
  proposal. It reuses only verified closed entries during pending scans.
  `store.list(strict=True, workers=2)` exposes the same checked file reader.
  Use 1 to 32 workers. Call `verify_review` to also compare audit membership.
- `verify_pending(store, bindings)` checks a nonempty group of
  `PendingBinding` objects against pending files, client, declaration ID
  and audit history. Supply the expected path and text from an independent
  journal. Hold the surrounding transaction lock throughout recovery.

### Incremental intake

`memdsl.checkpoint` provides local primitives for a host that owns an
append-only source, its access rules and the evidence journal.

1. Open `CheckpointStore(path, version="sample-v1")` and call
   `load(source, ledger_id="sample")`. Save the returned revision for
   compare-and-swap. An existing checkpoint requires its marker and exact
   prefix hash. If both files disappear, only an external inventory or
   backup can distinguish loss from first use.
2. Recheck deferred addresses with `verify_addresses`. Validate record and
   source membership using `verify_links`. Use `write_receipt(path, value)`
   on a filesystem with hard links to publish one canonical JSON object.
   Retain its digest independently for `read_receipt(path, expected)`.
3. Call `save(state, expected=prior.revision if prior else None)` only after
   durable output or explicit deferral. Set `version`, `ledger_id`, byte
   `size` and `verified_sha256` from the verified prefix. Include deferred
   evidence in the same state. Serialize unrelated stores at the host level.
4. For multi-store commits, persist `commit_intent` before applying changes.
   `verify_commit(record, revision=observed, recover=True)` requires a
   recoverable transition to the exact expected revision. Verify all side
   effects independently before marking a transaction settled. A digest
   checks bytes. It cannot confer permission or authenticate a writer.

### Read-only MCP server

`memdsl-mcp --read-only -w WORKSPACE` starts the same restricted server
as the MCPB installer. The server registers nine read tools, source
resources and no prompts. Proposal submission and queue listing are absent.
The fixed scopes are `read:summary` and `read:search`. The command refuses
conflicting scopes and client, staging or intent options. Authorize access
to the whole workspace before exposing raw source resources.

With the MCP extra installed, use
`memdsl.mcp_server.build_read_only_server([path])` to construct the
server and `inspect_read_only([path])` to inspect its diagnostics. Use
`parallel_reads=True` only in a dedicated process where every thread has
the same access rights. Existing `build_mcp_server` and default CLI
registrations are unchanged.

### Source integrity and evidence grouping

`memdsl.integrity.read_appends(path, consume, previous=cursor)` rechecks
the saved prefix and passes each complete new binary line to
`consume(number, raw)`. Stage effects in a disposable copy. Publish them
and the returned cursor together only after the final check succeeds.
`read_inputs(mapping, read, workers=3)` runs independent readers with a copy
of caller context and waits for submitted tasks before returning.

`memdsl.evidence.branch_membership(parents, current)` checks every parent
chain and returns the selected ancestry. Keep references to alternate
branches so a later revision can still be traced.

Hosts can pass an already authorized partition to
`memdsl.evidence.group_by_source` or `plan_batches`. Supply an opaque
identity for the complete evidence, keep disputed or restricted cases in
separate calls, and provide local measurements of the real serialization.
Use `EvidenceKey` and `Measurements` with `plan_batches` to keep co-visible
context neighbors together. Both functions return positions only and can
decline to rearrange a partition. Preserve input order when applying
results and revalidate source, permission and all limits before delivery.

### Retrieval and distribution helpers

- `memdsl.authority.claim_index` groups claims with caller-supplied
  normalization. Check `retired` even when `matches` contains a live claim.
  `projection_coverage(workspace, projected, invalid=...)` compares keys
  with searchable declarations. The host must check projected content.
- `memdsl.lexical.LiteralIndex.prepare` accepts normalized literals.
  `candidate(text, normalize, requirements)` can rule out a match. Always
  verify a candidate using the complete rule. Rebuild process-local masks
  after restart and use a stable, deterministic normalizer.
- `memdsl.integrity` exposes `file_revision`, `hash_prefix`, `matches_parts`,
  `write_utf8` and `tree_digest`. Use length framing for new digests.
  The optional `nul` mode supports comparison with earlier text inventories.
- `memdsl.distribution.verified_wheel` requires an independent version and
  SHA-256 pin for a MemDSL wheel. Use `reader_bytes` for the portable reader,
  `source_id` for an independent module map and `verify_installation` for
  the installed writer and reader. Review the bootstrap verifier separately
  before loading code. These offline helpers never fetch or install packages.
