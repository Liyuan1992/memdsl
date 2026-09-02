# memdsl Public Python API

Release baseline: memdsl `0.9.2`, carrying stable 0.8 contracts plus the
experimental Edge extension, 2026-09-03. `0.9.2` adds distribution metadata
and an MCPB installer on the `0.9.1` contract surface; no Python export,
schema id, or authority meaning changed.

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

```python
workspace = Workspace.load(["memory"])
diagnostics = lint(workspace)
pack = build_evidence_pack(workspace, "project release rules")
payload = pack.as_dict()

assert payload["schema_version"] == "memdsl.evidence_pack.v1"
active_context = payload["context"]
candidate_hits = payload["provisional"]
```

The schema id remains `memdsl.evidence_pack.v1`. The `provisional` field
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

Serialized packs also expose `search_trace` so a miss carries enough
information to retry instead of looking like absence. Version 0.8 additively adds
the report-only `view_id`/`source_fingerprint`, `indexes_used`, exact lexical
candidate-pool counts, permission-safe `quarantined_matches`, bounded
`vocabulary_suggestions`, deterministic `retry_queries`, and `truncated`.
The legacy trace fields and EvidencePack authority layers are unchanged.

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

`ENFORCEMENT_TABLE` freezes diagnostic scope independently from severity.
Duplicate full identity is workspace-blocking. Revision cycles quarantine the
explicit family. A fork quarantines successors in `quarantine` mode and the
target plus successors in `strict` mode. Use/multiple-module failures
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
