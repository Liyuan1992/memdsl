"""SDK-free service layer for the memdsl MCP server.

Builds plain-dict payloads over a `.mem` workspace so the whole contract
can be exercised without the MCP SDK installed; `memdsl.mcp_server` wires
these payloads into FastMCP tools and resources.

Every payload carries:

    schema_version   versioned payload shape, e.g. "memdsl.mcp.query.v1"
    boundary         the normative contract the caller must respect
    next_actions     what a well-behaved agent should do next

Access is gated by scopes (comma-separated in MEMDSL_MCP_SCOPES or passed
explicitly): "read:summary" for status/list/lint/source, "read:search"
for query/explain/check, and "write:candidate" for memory_propose.  The
optional "write:auto" scope is a deployment key for policy-authorized writes;
it is never enabled by default.  Pending proposals remain invisible.  Only a
candidate assertion that passes the non-configurable safety floor, an explicit
workspace policy, host identity, verified evidence, quota, and sampling may be
auto-approved into the PROVISIONAL layer.
"""

from __future__ import annotations

import datetime as _dt
from collections import Counter
from copy import deepcopy
import os
from dataclasses import replace
from typing import Callable, List, Mapping, Optional, Sequence, Union

from memdsl import __version__
from memdsl._wire import clip_text as _truncate, json_size
from memdsl.authority import current_declarations
from memdsl.compiler import (
    CompiledWorkspace,
    compile_workspace,
    source_state_signature,
)
from memdsl.compliance import check_compliance
from memdsl.edge import build_explicit_edge_catalog, explain_explicit_edge
from memdsl.graph import (
    MCP_TRACE_SCHEMA,
    MCP_TRACE_SCHEMA_V2,
    TRACE_DEFAULT_MAX_BYTES,
    TRACE_DEFAULT_MAX_DEPTH,
    TRACE_DEFAULT_MAX_EDGES,
    TRACE_DEFAULT_MAX_NODES,
    TraceAnchorError,
    TraceCursorError,
    _build_trace,
)
from memdsl.linter import lint
from memdsl.model import _declaration_fields
from memdsl.model import Workspace, Declaration
from memdsl.navigation import (
    MCP_CATALOG_SCHEMA,
    MCP_CATALOG_SCHEMA_V2,
    CATALOG_DEFAULT_LIMIT,
    CATALOG_DEFAULT_MAX_BYTES,
    CatalogCursorError,
    _build_memory_catalog,
)
from memdsl.parser import ParseError
from memdsl.query import (
    _build_evidence_pack,
    build_memory_map,
    explain as explain_text,
    render_memory_map_text,
    workspace_vocabulary,
)
from memdsl.policy import (
    AUTO_APPROVABLE_CAPABILITY,
    EvidenceVerification,
    PolicyError,
    ProposalContext,
    load_policy,
    verify_workspace_file_quote,
)
from memdsl.review import (
    AuditLogError, ReviewStore, _automatic_route_reservation_ids, _callable_name, _verification_result, staging_dir_for,
)
from memdsl.review_reporting import proposal_review_metadata, proposal_summary
from memdsl.schema import SchemaError
from memdsl.serving import (
    DEFAULT_READ_MAX_BYTES,
    MCP_CHECK_SCHEMA,
    MCP_EXPLAIN_SCHEMA,
    MCP_LIST_SCHEMA,
    MCP_QUERY_SCHEMA,
    ResolvedCursorError,
    _fit_check,
    _fit_query_payload,
    _legacy_list_page,
    _validated_bytes,
    _warn_empty_check,
    build_resolved_check,
    build_resolved_explain,
    build_resolved_list,
    build_resolved_query,
)
from memdsl.view import (
    _default_context, _diagnostic_key, _enforcement_summary, _validate_scope,
    diagnostic_summary, resolve_view,
)

SUMMARY_SCOPE = "read:summary"
SEARCH_SCOPE = "read:search"
HOST_INTENT_SCOPE = "host:intent"
WRITE_CANDIDATE_SCOPE = "write:candidate"
WRITE_AUTO_SCOPE = "write:auto"
DEFAULT_SCOPES = frozenset({SUMMARY_SCOPE, SEARCH_SCOPE, WRITE_CANDIDATE_SCOPE})

QUERY_BOUNDARY = (
    "MUST items are active hard rules to enforce, not context to weigh. "
    "SHOULD and CONTEXT contain active guidance and assertions. PROVISIONAL "
    "items are non-active, unconfirmed candidates and never carry MUST, "
    "SHOULD, CONTEXT, MISSING, or compliance authority. Surface CONFLICT "
    "items instead of silently resolving them."
)

RESOURCE_URIS = (
    "memdsl://status",
    "memdsl://catalog",
    "memdsl://map",
    "memdsl://types",
    "memdsl://files",
)

TOOL_NAMES = (
    "memory_catalog",
    "memory_map",
    "memory_query",
    "memory_trace",
    "memory_check",
    "memory_types",
    "memory_explain",
    "memory_list",
    "memory_lint",
    "memory_propose",
    "memory_review_list",
)
INTENT_TOOL_NAMES = ("memory_bind_intent", "memory_check_record")

PROPOSE_BOUNDARY = (
    "A proposal is not memory. It sits in the review queue and is never "
    "served by memory_query until a human approves it with "
    "`memdsl review approve`. Do not treat a pending proposal as an "
    "accepted fact or rule."
)

AUTO_APPROVED_BOUNDARY = (
    "This proposal was auto-approved as candidate-status provisional memory. "
    "It has not been human-confirmed. It never becomes MUST, SHOULD, CONTEXT, "
    "MISSING, or an enforceable compliance constraint while non-active. A "
    "human may later confirm or flag it and may supersede it through another "
    "reviewed declaration proposal."
)

NO_OP_BOUNDARY = (
    "This submission is an exact normalized duplicate. No second proposal or "
    "memory declaration was created; the response points to the existing record."
)


class MCPScopeError(PermissionError):
    """Raised when a requested operation is outside the configured scopes."""


EvidenceVerifier = Callable[
    [Optional[Mapping[str, object]], Sequence[str]],
    EvidenceVerification,
]
ProposalContextFactory = Callable[[str], ProposalContext]


def parse_scopes(value: Union[str, Sequence[str], None] = None) -> set:
    raw = value
    if raw is None:
        raw = os.getenv("MEMDSL_MCP_SCOPES", "")
    if isinstance(raw, str):
        items = [item.strip() for item in raw.split(",")]
    else:
        items = [str(item or "").strip() for item in raw]
    scopes = {item for item in items if item}
    return scopes or set(DEFAULT_SCOPES)


class MemdslMCPService:
    """Expose a `.mem` workspace as stable MCP-shaped payloads."""

    # Only a transport-owned instance can assume that Python callers have no
    # references to the mutable declarations behind its read projections.
    _transport_owned = False
    _parallel_source_reads = False

    def __init__(
        self,
        workspace_paths: Sequence[str],
        *,
        scopes: Union[str, Sequence[str], None] = None,
        staging: Optional[str] = None,
        client_name: str = "",
        evidence_verifier: Optional[EvidenceVerifier] = verify_workspace_file_quote,
        context_factory: Optional[ProposalContextFactory] = None,
        principal: str = "",
        principal_trusted: bool = False,
        principal_roles: Optional[Sequence[str]] = None,
        intent_catalog: Optional[dict] = None,
    ) -> None:
        paths = [os.path.abspath(str(p)) for p in workspace_paths if str(p).strip()]
        if not paths:
            raise ValueError("at least one workspace path is required")
        missing = [p for p in paths if not os.path.exists(p)]
        if missing:
            raise FileNotFoundError(f"workspace path(s) not found: {', '.join(missing)}")
        self.workspace_paths = paths
        self.scopes = parse_scopes(scopes)
        self._intent_catalog = deepcopy(intent_catalog)
        self.client_name = client_name or os.getenv("MEMDSL_MCP_CLIENT", "mcp-client")
        if evidence_verifier is not None and not callable(evidence_verifier):
            raise TypeError("evidence_verifier must be callable or None")
        if context_factory is not None and not callable(context_factory):
            raise TypeError("context_factory must be callable or None")
        self.evidence_verifier = evidence_verifier
        self.context_factory = context_factory
        self.principal = str(principal or "")
        self.principal_trusted = bool(principal_trusted)
        self.principal_roles = frozenset(
            str(item).strip() for item in (principal_roles or ())
            if str(item).strip())
        self._staging = staging
        self._review: Optional[ReviewStore] = None
        self._file_cache = None
        self._provided_compile: Optional[CompiledWorkspace] = None
        self._view_cache = None

    @property
    def review_store(self) -> ReviewStore:
        if self._review is None:
            self._review = ReviewStore(staging_dir_for(self.workspace_paths, self._staging))
        return self._review

    # ---- workspace loading ----

    def mem_files(self) -> List[str]:
        files: List[str] = []
        for path in self.workspace_paths:
            if os.path.isdir(path):
                for root, dirs, names in os.walk(path):
                    dirs[:] = sorted(dirs)
                    for name in sorted(names):
                        if name.endswith(".mem"):
                            files.append(os.path.join(root, name))
            elif path.endswith(".mem"):
                files.append(path)
        return sorted(files, key=lambda item: (os.path.normcase(item), item))

    def readable_mem_files(self, view) -> List[str]:
        """Return whole source files safe for the configured enforced View."""
        files = self.mem_files()
        if not view.enforcement_active:
            return files
        unauthorized_files = {item.file for item in view.unauthorized}
        return [path for path in files if path not in unauthorized_files]

    def workspace(self) -> Workspace:
        """Load source and compiled indexes, reloading on any source change."""
        return self._file_compile().workspace

    _file_workspace_provider = workspace

    def _file_compile(self) -> CompiledWorkspace:
        cached = self._file_cache
        paths = tuple(self.workspace_paths)
        if cached and cached[2] != paths:
            cached = None
        signature = source_state_signature(
            paths,
            extra_schema_files=cached[1].registry.schema_files if cached else (),
            parallel_reads=self._parallel_source_reads,
        )
        if cached and cached[0] == signature:
            return cached[1]
        for _ in range(3):
            # Keep syntax private to each attempt. Every file is still read
            # and all types, relations and visibility are rebuilt together.
            workspace, syntax = Workspace._reload_sources(paths, cached[3] if cached else {})
            compiled = compile_workspace(
                workspace, paths=paths)
            after = source_state_signature(
                paths,
                extra_schema_files=workspace.registry.schema_files,
                parallel_reads=self._parallel_source_reads,
            )
            if after == signature:
                self._file_cache = (signature, compiled, paths, syntax)
                return compiled
            signature = after
        raise ParseError("source kept changing while loading; retry the request")

    def compiled_workspace(self) -> CompiledWorkspace:
        """Return the cached internal compile for the live source workspace."""
        provider = self.workspace
        if getattr(provider, "__func__", None) is MemdslMCPService._file_workspace_provider:
            return self._file_compile()
        # Embedded hosts may replace workspace() with an in-memory provider.
        workspace = provider()
        snapshot = self._file_cache
        if snapshot and workspace is snapshot[1].workspace:
            return snapshot[1]
        compiled = self._provided_compile
        if compiled is None or compiled.workspace is not workspace:
            compiled = compile_workspace(workspace)
            self._provided_compile = compiled
        return compiled

    def require_scope(self, scope: str) -> None:
        if scope not in self.scopes and "all" not in self.scopes:
            raise MCPScopeError(
                f"memdsl MCP scope '{scope}' is required. "
                f"Configured scopes: {', '.join(sorted(self.scopes)) or '(none)'}"
            )

    @property
    def intent_tools_enabled(self) -> bool:
        return self._intent_catalog is not None and (
            "all" in self.scopes or {SEARCH_SCOPE, HOST_INTENT_SCOPE} <= self.scopes)

    @property
    def tool_names(self):
        return TOOL_NAMES + (INTENT_TOOL_NAMES if self.intent_tools_enabled else ())

    def _intent_view(self):
        self.require_scope(SEARCH_SCOPE)
        self.require_scope(HOST_INTENT_SCOPE)
        if self._intent_catalog is None:
            raise ValueError("no deployment intent catalog is configured")
        return self.resolved_view(self.compiled_workspace())

    def bind_intent(self, task, *, worlds=None, request_id="", no_activity=False, out_of_scope=False,
                    include_descriptions=False):
        """List visible activities, or bind the authorized host's feasible worlds before checking drafts."""
        from memdsl.applicability import (
            CONFIRMED_NO_ACTIVITY_VERSION, WORLD_RECORD_VERSION, TaskIntent, intent_request_id,
            record_worlds, visible_activity_ids,
        )
        schema = "memdsl.mcp.bind_intent.v1"
        try:
            view = self._intent_view()
            if not isinstance(task, str) or not task.strip():
                raise ValueError("task must be nonempty text")
            if type(no_activity) is not bool or type(out_of_scope) is not bool:
                raise ValueError("intent dispositions must be boolean")
            if type(include_descriptions) is not bool or (include_descriptions and worlds is not None):
                raise ValueError("include_descriptions is a boolean for listing options")
            catalog = self._intent_catalog
            visible = visible_activity_ids(view, catalog)
            bound = intent_request_id(view, task, catalog=catalog, observations=TaskIntent())
            if worlds is None:
                if request_id or no_activity or out_of_scope:
                    raise ValueError("supply worlds to bind an interpretation")
                options = _success(schema, "options", request_id=bound, activity_ids=visible)
                if include_descriptions:
                    entries = {entry["id"]: entry for entry in catalog["intents"]}
                    options["activities"] = [
                        {field: entries[key][field] for field in ("id", "domain", "action", "object")}
                        for key in visible
                    ]
                return options
            if request_id != bound:
                raise ValueError("intent options belong to a different request or view")
            allowed = set(visible)
            if (not isinstance(worlds, list) or not all(isinstance(w, list) and
                    all(isinstance(key, str) and key in allowed for key in w) for w in worlds)):
                raise ValueError("each world must list visible catalog activities")
            record = record_worlds(view, task, catalog=catalog, worlds=worlds,
                                   out_of_scope=out_of_scope, provenance=self.client_name,
                                   schema_version=CONFIRMED_NO_ACTIVITY_VERSION if no_activity else WORLD_RECORD_VERSION)
            return _success(schema, "bound", record=record)
        except (ParseError, SchemaError):
            return _failure(schema, "compiler_error", error="workspace compilation failed")
        except ValueError as exc:
            return _invalid_request(schema, "invalid_intent_request", str(exc))

    def check_record(self, task, candidate, *, record):
        """Replay this host's task-bound activity record and execute the deterministic guards."""
        from memdsl.applicability import (
            CONFIRMED_NO_ACTIVITY_VERSION, WORLD_RECORD_VERSION, check_record, visible_activity_ids,
        )
        schema = "memdsl.mcp.check_record.v1"
        try:
            view = self._intent_view()
            if (not isinstance(record, dict) or record.get("provenance") != self.client_name
                    or record.get("schema_version") not in (WORLD_RECORD_VERSION, CONFIRMED_NO_ACTIVITY_VERSION)):
                raise ValueError("expected a bound activity record from this host")
            # An input digest binds content, not authority. Filter even a correctly
            # re-created record against the same visible options as the bind call.
            allowed = set(visible_activity_ids(view, self._intent_catalog))
            worlds = record.get("worlds")
            if not isinstance(worlds, list) or not all(
                isinstance(w, dict) and isinstance(w.get("activities"), list) and
                all(isinstance(key, str) and key in allowed for key in w["activities"]) for w in worlds
            ):
                raise ValueError("each world must list visible catalog activities")
            result = check_record(view, task, candidate, catalog=self._intent_catalog, record=record)
            return _success(schema, result["verdict"], applicability=result)
        except (ParseError, SchemaError):
            return _failure(schema, "compiler_error", error="workspace compilation failed")
        except ValueError as exc:
            return _invalid_request(schema, "invalid_intent_record", str(exc))

    def resolved_view(self, compiled: Optional[CompiledWorkspace] = None):
        """Resolve the configured View without accepting tool-argument identity."""
        compiled = compiled or self.compiled_workspace()
        context = _default_context(compiled)
        if context.enforcement_mode != "report":
            context = replace(
                context, principal=self.principal or None,
                principal_trusted=self.principal_trusted,
                principal_roles=frozenset(self.principal_roles),
            )
        cached = self._view_cache
        if cached is not None and cached.compiled is compiled and cached.context == context:
            return cached
        view = resolve_view(compiled, context)
        snapshot = self._file_cache
        if self._transport_owned and snapshot and compiled is snapshot[1]:
            view = replace(view, _owned_snapshot=True)
            self._view_cache = view
        return view

    def _write_auto_granted(self) -> bool:
        return WRITE_AUTO_SCOPE in self.scopes or "all" in self.scopes

    def _base_proposal_context(self) -> tuple:
        """Build host-owned identity without accepting proposal/tool attestation."""
        if self.context_factory is None:
            return ProposalContext(client_id=self.client_name), ""
        try:
            context = self.context_factory(self.client_name)
        except Exception:
            return ProposalContext(client_id=self.client_name), "context_factory_exception"
        if not isinstance(context, ProposalContext):
            return ProposalContext(client_id=self.client_name), "context_factory_invalid"
        return context, ""

    def _proposal_context(self, ws: Workspace, source: str) -> ProposalContext:
        """Attach host-verified evidence, failing closed to an unverified proof."""
        context, context_error = self._base_proposal_context()
        if context.evidence_verification is not None:
            return context

        validation = self.review_store.validate(ws, source)
        evidence = (
            validation.declaration.evidence
            if validation.declaration is not None else None)
        if context_error or self.evidence_verifier is None:
            proof = EvidenceVerification.unverified(
                context_error or "evidence_verifier_unavailable", evidence=evidence)
        else:
            # The host may replace its verifier during a call. Read its current
            # name only when constructing a failure attestation.
            proof = _verification_result(
                evidence, lambda: self.evidence_verifier(evidence, self.workspace_paths),
                lambda: _callable_name(self.evidence_verifier))
        return context.with_evidence(proof)

    def _automation_effective(self, policy, ws: Workspace, auto_today: int) -> bool:
        """Whether this service configuration can still auto-route a safe type."""
        if (
            policy is None
            or not self._write_auto_granted()
            or policy.sample_to_queue_percent >= 100
            or auto_today >= policy.max_auto_approve_per_day
        ):
            return False
        context, context_error = self._base_proposal_context()
        if context_error or context.client_id not in policy.trusted_clients:
            return False
        if self.evidence_verifier is None:
            proof = context.evidence_verification
            if proof is None or not proof.verified:
                return False
        for rule in policy.rules:
            rule_clients = rule.match.get("client")
            if rule_clients and context.client_id not in rule_clients:
                continue
            scopes = rule.match.get("scope")
            excluded_scopes = set(rule.match.get("scope_not", ()))
            if scopes and not any(
                    scope and str(scope).strip().lower() != "global"
                    and scope not in excluded_scopes
                    for scope in scopes):
                continue
            for kind in rule.match["kind"]:
                descriptor = ws.registry.resolve(kind)
                if (
                    descriptor is not None
                    and descriptor.runtime_role == "assertion"
                    and descriptor.has_capability(AUTO_APPROVABLE_CAPABILITY)
                ):
                    return True
        return False

    def _workspace_error(
        self,
        schema_version: str,
        exc: Union[ParseError, SchemaError],
    ) -> dict:
        status = "schema_error" if isinstance(exc, SchemaError) else "parse_error"
        return _failure(
            schema_version, status,
            error=str(exc),
            next_actions=[
                "Run `memdsl lint` on the workspace and fix the reported source, "
                "manifest, or schema file.",
            ],
        )

    # ---- read surfaces ----

    def _compile_for_read(self, schema):
        try:
            return self.compiled_workspace(), None
        except (ParseError, SchemaError) as exc:
            return None, self._workspace_error(schema, exc)

    def status(self) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.status.v1"
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        ws = compiled.workspace
        view = self.resolved_view(compiled)
        policy_present = os.path.isfile(
            os.path.join(self.review_store.staging_dir, "policy.json"))
        try:
            policy = load_policy(self.review_store.staging_dir, registry=ws.registry)
            if policy is not None:
                self.review_store.validate_policy_target(
                    policy, self.workspace_paths)
        except PolicyError as exc:
            return _diagnostic_failure(
                schema, "policy_invalid", str(exc),
                policy_present=policy_present,
                policy_valid=False,
                write_auto_granted=self._write_auto_granted(),
                boundary=(
                    "A configured review policy is invalid. Writes fail closed "
                    "until the operator fixes or removes policy.json."
                ),
            )
        try:
            audit = self.review_store.audit_entries(strict=True)
        except AuditLogError as exc:
            return _diagnostic_failure(
                schema, "audit_invalid", str(exc),
                policy_present=policy_present,
                policy_valid=policy is not None,
                policy_hash=policy.source_hash if policy is not None else "",
                write_auto_granted=self._write_auto_granted(),
                boundary=(
                    "The append-only audit log cannot be replayed reliably. "
                    "Automatic approval is disabled until it is repaired."
                ),
            )
        auto_ids, reviewed_ids = _automatic_review_ids(audit)
        today = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
        auto_today = len(_automatic_route_reservation_ids(audit, today))
        write_auto = self._write_auto_granted()
        automation_effective = self._automation_effective(policy, ws, auto_today)
        if view.enforcement_active:
            hidden = {id(item) for item in view.unauthorized}
            readable_excluded = (item for item in view.excluded if id(item) not in hidden)
            visible = (*view.authoritative, *view.provisional, *view.quarantined, *readable_excluded)
            files = {item.file for item in visible}
            active, provisional = len(view.authoritative), len(view.provisional)
            schema_files = [os.path.basename(path) for path in ws.registry.schema_files]
            view_info = view.envelope(include_diagnostics=False)
            summary = view.envelope(
                include_diagnostics=False, include_quarantined=False)["diagnostic_summary"]
        else:
            current = current_declarations(compiled)
            visible, files = ws.declarations, ws.files
            active = sum(item.status == "active" for item in current)
            provisional = len(current) - active
            schema_files = list(ws.registry.schema_files)
            view_info, summary = view.metadata(), view.diagnostic_summary()
        kinds = dict(sorted(Counter(item.kind for item in visible).items()))
        payload = {
            "ok": not view.blocked if view.enforcement_active else True,
            "schema_version": "memdsl.mcp.status.v2" if view.enforcement_active else schema,
            "server": "memdsl",
            "version": __version__,
            **({} if view.enforcement_active else {"workspace_paths": list(self.workspace_paths)}),
            "files": len(files),
            "declarations": len(visible),
            "active_declarations": active,
            "provisional_declarations": provisional,
            "kinds": kinds,
            "types": kinds.copy(),
            "registered_types": ws.registry.names(),
            "schema_files": schema_files,
            "workspace_schema_version": compiled.workspace_schema_version,
            "linking_visibility": compiled.linking_visibility,
            "workspace_enforcement_mode": compiled.enforcement_mode,
            "view": view_info,
            "diagnostic_summary": summary,
            "scopes": sorted(self.scopes),
            "resources": list(RESOURCE_URIS),
            "tools": list(self.tool_names),
            "pending_proposals": len(self.review_store.list(status="pending")),
            "policy_present": policy_present,
            "policy_valid": True,
            "policy_hash": policy.source_hash if policy is not None else "",
            "write_auto_granted": write_auto,
            "automation_effective": automation_effective,
            "auto_approvals_today": auto_today,
            "max_auto_approve_per_day": (
                policy.max_auto_approve_per_day if policy is not None else 0),
            "unaudited_auto_approvals": len(auto_ids - reviewed_ids),
            "boundary": (
                "Pending proposals are never served. Automatic approval is "
                "available only for policy- and type-opted-in candidate "
                "assertions with a trusted client, verified evidence, write:auto, "
                "quota, and sampling approval; they remain PROVISIONAL until a "
                "human-approved revision activates or supersedes them."
            ),
        }
        if view.enforcement_active:
            payload["status"] = view.status
            payload["quarantined_declarations"] = len(view.quarantined)
        if ws.explicit_edges_enabled:
            readable_edge_catalog = build_explicit_edge_catalog(
                view, include_inactive=True)
            visible_by_key = {
                _diagnostic_key(item): item
                for item in view.visible_diagnostics()
            }
            status_diagnostics = [
                visible_by_key[key] for key in map(_diagnostic_key, compiled.diagnostics)
                if key in visible_by_key
            ]
            if view.enforcement_active:
                blocking = set(view.blocking_diagnostics)
                payload["view"]["diagnostic_summary"] = _enforcement_summary(
                    status_diagnostics, [d for d in status_diagnostics if d in blocking])
            payload.update({
                "schema_version": (
                    "memdsl.mcp.status.explicit-edge.experimental.v1"),
                "explicit_edges": readable_edge_catalog["total"],
                "authoritative_explicit_edges": sum(
                    1 for item in readable_edge_catalog["edges"]
                    if item["authoritative_graph"]),
                "registered_edge_relations": ws.registry.edge_relation_names(),
                "edge_contract": "experimental-v1",
                "diagnostic_summary": diagnostic_summary(status_diagnostics),
                "boundary": (
                    payload["boundary"]
                    + " Explicit Edges always queue for a human; Source remains "
                    "authority and review/audit is not a non-bypassable ledger."
                ),
            })
        return payload

    def memory_map(self) -> dict:
        """Compact per-module index of all active memory, for session start."""
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.map.v1"
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        view = self.resolved_view(compiled)
        if view.enforcement_active:
            return _failure(
                "memdsl.mcp.map.v2", "unsupported_view",
                view=view.envelope(include_diagnostics=False),
                boundary=(
                    "Map v1 is a legacy/report projection and cannot represent "
                    "quarantine authority safely."
                ),
                next_actions=[
                    "Use memory_catalog, memory_query, memory_list, and "
                    "memory_explain, which return Phase 5 v2 envelopes."
                ],
            )
        map_data = build_memory_map(compiled)
        return _success(
            schema,
            declarations=map_data["declarations"],
            modules=map_data["modules"],
            vocabulary=map_data["vocabulary"],
            rendered_text=render_memory_map_text(map_data),
            boundary=(
                "The map is a navigation index, not the memory itself: "
                "claims are truncated and carry no evidence. Call "
                "memory_explain (or read the .mem source) before citing or "
                "acting on any item."
            ),
            next_actions=[
                "Keep this map in context and query with the map's own "
                "nouns (subjects, scopes, module names).",
                "Call memory_explain on an id for full evidence and relations.",
            ],
        )

    def catalog(
        self,
        *,
        module: Optional[str] = None,
        types: Optional[Sequence[str]] = None,
        subject: Optional[str] = None,
        scope: Optional[str] = None,
        statuses: Optional[Sequence[str]] = None,
        limit: int = CATALOG_DEFAULT_LIMIT,
        max_bytes: int = CATALOG_DEFAULT_MAX_BYTES,
        cursor: Optional[str] = None,
        order: str = "asc",
        representation: str = "structured",
    ) -> dict:
        """Return one bounded Catalog page without changing Map v1."""
        self.require_scope(SUMMARY_SCOPE)
        return self._navigation_page(
            "catalog", (MCP_CATALOG_SCHEMA, MCP_CATALOG_SCHEMA_V2), _build_memory_catalog,
            module=module, types=types, subject=subject, scope=scope,
            statuses=statuses, limit=limit, max_bytes=max_bytes, cursor=cursor,
            order=order, representation=representation,
        )

    def query(
        self,
        query: str,
        *,
        kinds: Optional[Sequence[str]] = None,
        types: Optional[Sequence[str]] = None,
        subject: Optional[str] = None,
        scope: Optional[str] = None,
        limit: int = 8,
        max_bytes: int = DEFAULT_READ_MAX_BYTES,
    ) -> dict:
        self.require_scope(SEARCH_SCOPE)
        schema = "memdsl.mcp.query.v1"
        query_text = str(query or "").strip()
        if not query_text:
            return _failure(
                schema, "invalid",
                error="query_required",
                next_actions=["Provide a non-empty query."],
            )
        compiled, error = self._compile_for_read(schema)
        view = self.resolved_view(compiled) if error is None else None
        limit = _clamp_int(limit, 0, 50, 8)
        if view is not None and view.enforcement_active:
            return _resolved_read(
                "query", MCP_QUERY_SCHEMA, build_resolved_query, view, query_text,
                kinds=kinds, types=types, subject=subject, scope=scope, limit=limit, max_bytes=max_bytes,
            )
        try:
            _validate_scope(scope)
            byte_limit = _validated_bytes(max_bytes)
        except (TypeError, ValueError, OverflowError) as exc:
            return _invalid_request(
                schema, "invalid_query_request", str(exc),
                next_actions=["Correct the query scope or budget and retry."])
        if error is not None:
            if json_size(error) > byte_limit:
                error.update(error="Workspace diagnostic exceeds max_bytes.",
                             truncated=True, completeness="blocked")
            return error
        pack = _build_evidence_pack(
            view, query_text,
            kinds=list(kinds) if kinds else None,
            types=list(types) if types else None,
            subject=subject or None,
            scope=scope,
            limit=limit,
        )
        pack_dict = pack.as_dict()
        matched = bool(
            pack_dict["must"]
            or pack_dict["should"]
            or pack_dict["context"]
            or pack_dict.get("provisional")
        )
        next_actions = []
        if matched:
            next_actions.append(
                "Call memory_explain on any [id] before citing it as evidence.")
        if pack_dict["missing"]:
            next_actions.append(
                "MISSING lists known gaps and open issues; treat them as unknowns, not as absence of rules."
            )
        retry_queries = pack.trace.get("retry_queries", [])
        if retry_queries:
            next_actions.append(
                "Retry with suggested workspace vocabulary: "
                + "; ".join(str(item) for item in retry_queries)
            )
        if pack.trace.get("dialect_candidate"):
            next_actions.append(
                "A dialect candidate template is available in "
                "evidence_pack.search_trace.dialect_candidate. Add trusted "
                "evidence and submit it through memory_propose; pending "
                "mappings never route."
            )
        payload = _success(
            schema, "ok" if matched else "no_match",
            evidence_pack=pack_dict,
            rendered_text=pack.render_text(),
            boundary=QUERY_BOUNDARY,
            next_actions=next_actions,
        )
        if not matched:
            # A miss is a retry signal, not proof of absence: say what the
            # filters hid and which vocabulary this workspace answers to.
            excluded = pack.trace.get("excluded_by_filters_total", 0)
            if excluded:
                next_actions.append(
                    f"{excluded} declaration(s) matched the query but were "
                    "excluded by your types/subject filter; see "
                    "evidence_pack.search_trace.excluded_by_filters and retry "
                    "without the filter, or memory_explain those ids directly."
                )
            next_actions.append(
                "No match: re-ask using this workspace's own vocabulary "
                "(see vocabulary.subjects/aliases/scopes/types), or call "
                "memory_list to browse declarations."
            )
            payload["vocabulary"] = workspace_vocabulary(compiled, scope=scope)
        return _fit_query_payload(payload, byte_limit, legacy_must=pack.must)

    def trace(
        self,
        anchors: Sequence[str],
        *,
        direction: str = "outgoing",
        relations: Optional[Sequence[str]] = None,
        max_depth: int = TRACE_DEFAULT_MAX_DEPTH,
        max_nodes: int = TRACE_DEFAULT_MAX_NODES,
        max_edges: int = TRACE_DEFAULT_MAX_EDGES,
        max_bytes: int = TRACE_DEFAULT_MAX_BYTES,
        cursor: Optional[str] = None,
        include_provisional: bool = False,
        include_quarantined_metadata: bool = False,
    ) -> dict:
        """Return one bounded deterministic BFS Trace page."""
        self.require_scope(SEARCH_SCOPE)
        return self._navigation_page(
            "trace", (MCP_TRACE_SCHEMA, MCP_TRACE_SCHEMA_V2), _build_trace,
            anchors, direction=direction, relations=relations,
            max_depth=max_depth, max_nodes=max_nodes, max_edges=max_edges, max_bytes=max_bytes,
            cursor=cursor, include_provisional=include_provisional,
            include_quarantined_metadata=include_quarantined_metadata,
        )

    def _navigation_page(self, surface, schemas, build, *args, **options):
        schema = schemas[0]
        try:
            view = self.resolved_view(self.compiled_workspace())
            if view.enforcement_active:
                schema = schemas[1]
            return build(view, *args, schemas=schemas, **options)
        except (ParseError, SchemaError) as exc:
            return self._workspace_error(schema, exc)
        except ValueError as exc:
            catalog = surface == "catalog"
            if isinstance(exc, CatalogCursorError if catalog else TraceCursorError):
                return _cursor_failure(schema, surface, exc)
            if not catalog and isinstance(exc, TraceAnchorError):
                return _diagnostic_failure(
                    schema, exc.code, str(exc),
                    next_actions=["Use memory_list or memory_query to choose a readable, serviceable full declaration id."],
                )
            advice = ("Correct the Catalog filters or budget and retry." if catalog
                      else "Correct the Trace request and retry.")
            return _invalid_request(schema, f"invalid_{surface}_request", str(exc), next_actions=[advice])

    def explain(
        self,
        decl_id: str,
        *,
        max_bytes: int = DEFAULT_READ_MAX_BYTES,
        impact: bool = False,
    ) -> dict:
        self.require_scope(SEARCH_SCOPE)
        schema = "memdsl.mcp.explain.v1"
        try:
            _validated_bytes(max_bytes)
        except ValueError as exc:
            return _invalid_request(schema, "invalid_explain_request", str(exc))
        payload = self._explain(decl_id, max_bytes, impact)
        if json_size(payload) <= max_bytes:
            return payload
        if "rendered_text" in payload:
            payload.pop("rendered_text")
            payload.update(truncated=True, completeness="partial")
            if json_size(payload) <= max_bytes:
                return payload
        return _read_too_large(payload)

    def _explain(self, decl_id, max_bytes, impact):
        schema = "memdsl.mcp.explain.v1"
        ref = str(decl_id or "").strip()
        if not ref:
            return _failure(
                schema, "invalid",
                error="id_required",
                next_actions=["Pass a declaration id (type:name or name)."],
            )
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        view = self.resolved_view(compiled)
        if impact:
            from memdsl.audit import declaration_impact
            return declaration_impact(view, ref, max_bytes=max_bytes)
        if (
            compiled.workspace.explicit_edges_enabled
            and ref.startswith(("relation_edge:", "explicit_edge:"))
        ):
            payload = explain_explicit_edge(view, ref)
            payload["schema_version"] = (
                "memdsl.mcp.explain.explicit-edge.experimental.v1")
            if json_size(payload) > max_bytes:
                return _failure(
                    payload["schema_version"], "too_large",
                    error="edge_explain_exceeds_max_bytes",
                    next_actions=["Increase max_bytes and retry the exact Edge id."],
                )
            return payload
        if view.enforcement_active:
            return _resolved_read("explain", MCP_EXPLAIN_SCHEMA, build_resolved_explain, view, ref, max_bytes=max_bytes)
        resolution = compiled.resolve_reference(ref)
        if resolution.status == "ambiguous":
            duplicate_full_id = bool(
                ":" in ref and len(compiled.occurrences_by_id.get(ref, ())) > 1)
            return _failure(
                schema, "ambiguous",
                error=(
                    "duplicate_declaration_id"
                    if duplicate_full_id else "ambiguous_reference"),
                id=ref,
                candidate_ids=sorted(set(resolution.candidate_ids)),
                occurrences=len(
                    compiled.occurrences_by_id.get(ref, ()))
                    if duplicate_full_id else len(resolution.candidate_ids),
                next_actions=[
                    "Fix duplicate declaration ids in source before explaining "
                    "this id."
                    if duplicate_full_id else
                    "Pass a unique full declaration id (type:name)."
                ],
            )
        d = resolution.declaration
        if d is None:
            return _failure(
                schema, "not_found",
                id=ref,
                next_actions=["Call memory_list to browse available declaration ids."],
            )
        referenced_by = [
            {"id": edge.source_id, "relation": edge.relation}
            for edge in compiled.legacy_incoming(d)
        ]
        return _success(
            schema,
            declaration={
                **_declaration_fields(d, "id", "type", "kind", "runtime_role", "capabilities", "name",
                                      "module", "status", "subject", "force", "scope", "confidence",
                                      "lifecycle", "access_policy", "claim", "file", "line"),
                "relations": d.relations(),
                "referenced_by": referenced_by,
                "evidence": d.evidence or {},
                "fields": {k: v for k, v in d.fields.items() if k != "evidence"},
            },
            rendered_text=explain_text(compiled, ref),
            boundary=(
                "evidence.quote and source anchor this declaration to its origin; "
                "cite the declaration id, do not paraphrase it as your own inference."
            ),
        )

    def check(
        self,
        task: str,
        candidate: str,
        *,
        subject: Optional[str] = None,
        scope: Optional[str] = None,
        exceptions: Optional[Sequence[str]] = None,
        max_bytes: int = DEFAULT_READ_MAX_BYTES,
    ) -> dict:
        """Preflight a proposed action or draft against applicable MUST rules."""
        self.require_scope(SEARCH_SCOPE)
        schema = "memdsl.mcp.check.v1"
        try:
            _validate_scope(scope)
            _validated_bytes(max_bytes)
        except ValueError as exc:
            return _invalid_request(schema, "invalid_check_request", str(exc))
        task_text = str(task or "").strip()
        candidate_text = str(candidate or "").strip()
        if not task_text or not candidate_text:
            return _failure(
                schema, "invalid",
                error="task_and_candidate_required",
                next_actions=[
                    "Provide both the attempted task and the candidate action or draft.",
                ],
            )
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error if json_size(error) <= max_bytes else _read_too_large(error)
        view = self.resolved_view(compiled)
        if view.enforcement_active:
            return _resolved_read(
                "check", MCP_CHECK_SCHEMA, build_resolved_check, view, task_text, candidate_text,
                subject=subject, scope=scope, exceptions=exceptions, max_bytes=max_bytes,
            )
        pack = check_compliance(
            compiled, task_text, candidate_text,
            subject=subject or None,
            scope=scope,
            exceptions=list(exceptions or []),
        )
        next_action = {
            "block": "Do not use the candidate. Revise it to remove every cited violation, then call memory_check again.",
            "needs_review": "Do not assume approval. Route each unknown constraint to a human or semantic evaluator.",
        }.get(pack.verdict, "The deterministic guard checks passed; continue to respect the cited MUST declarations.")
        payload = _success(
            schema, pack.verdict,
            compliance_pack=pack.as_dict(),
            rendered_text=pack.render_text(),
            boundary=(
                "BLOCK forbids the candidate. NEEDS_REVIEW is not approval: it means "
                "an applicable natural-language constraint lacks a deterministic guard."
            ),
            next_actions=[next_action],
        )
        _warn_empty_check(payload)
        return _fit_check(payload, max_bytes)

    def list_declarations(
        self,
        *,
        kind: Optional[str] = None,
        memory_type: Optional[str] = None,
        subject: Optional[str] = None,
        include_inactive: bool = False,
        limit: int = 100,
        max_bytes: int = DEFAULT_READ_MAX_BYTES,
        cursor: Optional[str] = None,
        include_quarantined_metadata: bool = True,
        scope: Optional[str] = None,
    ) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.list.v1"
        try:
            _validate_scope(scope)
            _validated_bytes(max_bytes)
        except ValueError as exc:
            return _invalid_request(schema, "invalid_list_request", str(exc))
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error if json_size(error) <= max_bytes else _read_too_large(error)
        view = self.resolved_view(compiled)
        requested_type = memory_type or kind
        if (
            compiled.workspace.explicit_edges_enabled
            and requested_type in {"relation_edge", "explicit_edge"}
        ):
            if scope is not None:
                return _failure(
                    "memdsl.mcp.list.explicit-edge.experimental.v1", "invalid",
                    error="explicit_edges_do_not_use_scope_filter",
                )
            if subject:
                return _failure(
                    "memdsl.mcp.list.explicit-edge.experimental.v1", "invalid",
                    error="explicit_edges_do_not_use_subject_filter",
                )
            if cursor:
                return _failure(
                    "memdsl.mcp.list.explicit-edge.experimental.v1", "invalid",
                    error="explicit_edge_cursor_not_supported",
                )
            limit = _clamp_int(limit, 1, 500, 100)
            byte_limit = _clamp_int(
                max_bytes, 1024, 1024 * 1024, DEFAULT_READ_MAX_BYTES)
            catalog = build_explicit_edge_catalog(
                view, include_inactive=include_inactive)
            payload = _success(
                "memdsl.mcp.list.explicit-edge.experimental.v1",
                total=catalog["total"],
                items=[],
                truncated=catalog["total"] > limit,
                boundary=catalog["boundary"],
                next_actions=[
                    "Call memory_explain with an exact relation_edge:<id>."
                ],
            )
            for item in catalog["edges"][:limit]:
                candidate = dict(payload)
                candidate["items"] = payload["items"] + [item]
                if json_size(candidate) > byte_limit:
                    payload["truncated"] = True
                    break
                payload["items"].append(item)
            return payload
        if view.enforcement_active:
            return _resolved_read(
                "list", MCP_LIST_SCHEMA, build_resolved_list, view, kind=kind, memory_type=memory_type,
                subject=subject, scope=scope, limit=limit, max_bytes=max_bytes, cursor=cursor,
                include_provisional=True, include_quarantined_metadata=include_quarantined_metadata,
            )
        limit = _clamp_int(limit, 1, 500, 100)
        pool = (
            compiled.declarations
            if include_inactive else current_declarations(compiled)
        )
        matches = [d for d in pool
                   if (not requested_type or d.kind == requested_type)
                   and (not subject or d.subject == subject)
                   and (scope is None or d.scope == scope)]

        def render(d):
            return {
                **_declaration_fields(d, "id", "type", "kind", "runtime_role", "capabilities",
                                      "subject", "scope", "status"),
                "claim": _truncate(d.claim_text, 200),
                "file": d.file,
                "line": d.line,
                "has_evidence": bool(d.evidence),
            }
        return _resolved_read(
            "list", schema, _legacy_list_page, view, matches, render,
            filters=[requested_type, subject, scope, include_inactive],
            limit=limit, max_bytes=max_bytes, cursor=cursor,
        )

    def list_types(self) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.types.v1"
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        items = [descriptor.as_dict() for descriptor in compiled.registry.descriptors()]
        payload = _success(
            schema,
            total=len(items),
            schema_files=list(compiled.registry.schema_files),
            types=items,
            next_actions=[
                "Choose a loaded domain type whose runtime_role and required_fields match the memory being proposed.",
            ],
        )
        if compiled.workspace.explicit_edges_enabled:
            payload["schema_version"] = (
                "memdsl.mcp.types.explicit-edge.experimental.v1")
            payload["edge_relations"] = [
                descriptor.as_dict()
                for descriptor in compiled.registry.edge_relation_descriptors()
            ]
            payload["edge_contract"] = "experimental-v1"
        return payload

    def lint_workspace(self) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.lint.v1"
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        ws = compiled.workspace
        diags = lint(compiled)
        view = self.resolved_view(compiled)
        visible_keys = {_diagnostic_key(item) for item in view.visible_diagnostics()}
        if ws.explicit_edges_enabled or view.enforcement_active:
            diags = [item for item in diags if _diagnostic_key(item) in visible_keys]
        errors = sum(d.severity == "error" for d in diags)
        warnings = sum(d.severity == "warning" for d in diags)
        if view.enforcement_active:
            envelope = view.envelope()
            rows = envelope.pop("diagnostics")
            details = envelope["diagnostic_summary"]
            summary = {key: details[key] for key in ("total", "errors", "warnings")}
            summary["view"] = {**details, "codes": dict(details["codes"])}
            schema = "memdsl.mcp.lint.v2"
        else:
            rows = [item.as_dict() for item in diags]
            summary = {
                "total": len(diags),
                "errors": errors,
                "warnings": warnings,
                "compiler": diagnostic_summary([
                    item for item in compiled.diagnostics if _diagnostic_key(item) in visible_keys]),
            }
        payload = {
            "ok": errors == 0 and not view.blocked,
            "schema_version": schema,
            "status": (
                "compiler_error" if view.blocked
                else "ok" if errors == 0 else "errors"),
            "declarations": len(ws.declarations),
            "errors": errors,
            "warnings": warnings,
            "diagnostic_summary": summary,
            "diagnostics": rows,
            "boundary": "Diagnostics describe the memory source; fixing it is a human edit, not an MCP write.",
        }
        if view.enforcement_active:
            payload["view"] = envelope
        if ws.explicit_edges_enabled:
            catalog = build_explicit_edge_catalog(view, include_inactive=True)
            payload["schema_version"] = "memdsl.mcp.lint.explicit-edge.experimental.v1"
            payload["explicit_edges"] = catalog["total"]
            payload["edge_events"] = sum(len(item["events"]) for item in catalog["edges"])
        return payload

    # ---- governed writes ----

    def propose(self, source: str, *, reason: str = "") -> dict:
        self.require_scope(WRITE_CANDIDATE_SCOPE)
        schema = "memdsl.mcp.propose.v2"
        try:
            ws = self.workspace()
        except (ParseError, SchemaError) as exc:
            return self._workspace_error(schema, exc)
        try:
            policy = load_policy(self.review_store.staging_dir, registry=ws.registry)
        except PolicyError as exc:
            return _diagnostic_failure(
                schema, "policy_invalid", str(exc),
                boundary=(
                    "A configured policy is invalid. Nothing was staged or "
                    "approved; fix or remove policy.json before retrying."
                ),
                next_actions=[
                    "Run `memdsl review policy validate <workspace>` and fix every error."
                ],
            )
        write_auto = self._write_auto_granted()
        context = self._proposal_context(ws, source) if policy is not None else None
        try:
            result = self.review_store.submit(
                self.workspace_paths,
                source,
                reason=reason,
                client=self.client_name,
                policy=policy,
                context=context,
                blocking_reasons=([] if write_auto else ["write_auto_not_granted"]),
                write_auto_granted=write_auto,
                evidence_verifier=self.evidence_verifier,
            )
        except PolicyError as exc:
            return _diagnostic_failure(
                schema, "policy_invalid", str(exc),
                boundary=(
                    "The review policy or its automatic target is unsafe. "
                    "Nothing was auto-approved."
                ),
                next_actions=[
                    "Run `memdsl review policy validate <workspace>` and correct the policy."
                ],
            )
        except AuditLogError as exc:
            return _diagnostic_failure(
                schema, "audit_invalid", str(exc),
                boundary=(
                    "The append-only audit cannot be replayed reliably, so "
                    "policy routing failed closed before automatic approval."
                ),
                next_actions=[
                    "Inspect and repair the audit log without deleting valid history."
                ],
            )
        if not result["ok"]:
            return _failure(
                schema, "invalid",
                errors=result.get("errors", []),
                warnings=result.get("warnings", []),
                boundary=PROPOSE_BOUNDARY,
                next_actions=[
                    "Fix the declaration source: it must parse to exactly one declaration "
                    "and pass lint against the live workspace (types with the "
                    "requires_evidence capability need a verbatim evidence quote).",
                ],
            )
        route = str(result.get("route") or "queued")
        rule = str(result.get("rule") or result.get("route_rule") or "no_policy")
        reason_codes = list(result.get("reason_codes") or (
            ["policy_missing"] if policy is None else ["human_review_required"]))
        is_explicit_edge = str(result.get("declaration_id", "")).startswith((
            "relation_edge:", "relation_edge_event:"))
        if route == "auto_approved":
            boundary = AUTO_APPROVED_BOUNDARY
            next_actions = [
                "Treat the new declaration only as PROVISIONAL candidate memory.",
                "Use `memdsl review digest <workspace>` and `memdsl review audit` "
                "to confirm or flag policy-approved items.",
            ]
        elif route == "no_op":
            boundary = NO_OP_BOUNDARY
            next_actions = [
                "Use the returned existing proposal or declaration id; do not resubmit it."
            ]
        elif is_explicit_edge:
            boundary = (
                "An explicit Edge proposal is not graph authority. The "
                "immutable Phase 6 floor requires human confirmation in a "
                "dedicated Edge target file; pending records are never served."
            )
            next_actions = [
                "Use `memdsl edge confirm <workspace> "
                f"{result.get('proposal_id', '')}` after human review."
            ]
        else:
            boundary = (
                PROPOSE_BOUNDARY
                + (f" Routing reason: {reason_codes[0]}."
                   if reason_codes else "")
            )
            next_actions = [
                "Tell the user the proposal is pending and how to review it: "
                "`memdsl review list <workspace>` then "
                f"`memdsl review approve <workspace> {result.get('proposal_id', '')} --into <file.mem>`.",
            ]
        payload = _success(
            schema, result.get("status", "pending_review"),
            route=route,
            proposal_id=result.get("proposal_id", ""),
            declaration_id=result.get("declaration_id", ""),
            path=result.get("path", ""),
            rule=rule,
            reason_codes=reason_codes,
            assessment_hash=result.get("assessment_hash", ""),
            eligible_route=result.get("eligible_route", route),
            warnings=result.get("warnings", []),
            boundary=boundary,
            next_actions=next_actions,
        )
        for key in ("merged_into", "content_hash", "policy_hash", "duplicate_of", "approval_error"):
            if result.get(key):
                payload[key] = result.get(key)
        return payload

    def list_proposals(self, *, status: str = "pending", limit: int = 50) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.review_list.v1"
        if status not in ("pending", "approved", "rejected", "all"):
            return _failure(
                schema, "invalid",
                error="status must be pending, approved, rejected, or all",
            )
        limit = _clamp_int(limit, 1, 200, 50)
        try:
            audit = self.review_store.audit_entries(strict=True)
        except AuditLogError as exc:
            return _diagnostic_failure(schema, "audit_invalid", str(exc))
        metadata = proposal_review_metadata(audit)
        proposals = [
            proposal_summary(proposal, metadata.get(proposal.id, {}))
            for proposal in self.review_store.list(status=status)
        ]
        return _success(
            schema,
            filter=status,
            total=len(proposals),
            proposals=proposals[:limit],
            boundary=(
                "Pending proposals remain invisible. Policy-approved candidate "
                "assertions are PROVISIONAL and may receive a later human "
                "confirm or flag; high-risk and superseding writes require a "
                "human decision."
            ),
            next_actions=[
                "Use the memdsl review CLI for approve/reject, digest, stats, "
                "and post-review audit decisions.",
            ],
        )

    # ---- source resources ----

    def list_files(self) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.files.v1"
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        ws = compiled.workspace
        view = self.resolved_view(compiled)
        per_file = Counter(d.file for d in ws.declarations)
        files = [
            {"file_id": str(i),
             "path": os.path.basename(path) if view.enforcement_active else path,
             "declarations": per_file[path]}
            for i, path in enumerate(self.readable_mem_files(view))
        ]
        return _success(
            "memdsl.mcp.files.v2" if view.enforcement_active else schema,
            files=files,
            next_actions=["Read memdsl://file/{file_id} for the raw .mem source."],
        )

    def read_file(self, file_id: str) -> dict:
        self.require_scope(SUMMARY_SCOPE)
        schema = "memdsl.mcp.file.v1"
        compiled, error = self._compile_for_read(schema)
        if error is not None:
            return error
        view = self.resolved_view(compiled)
        all_files = self.mem_files()
        files = self.readable_mem_files(view)
        ref = str(file_id or "").strip()
        index: Optional[int] = None
        if ref.isdecimal():
            number = 0
            for digit in ref:
                number = number * 10 + int(digit)
                if number >= len(files):
                    break
            else:
                index = number
        if index is None:
            for i, path in enumerate(files):
                if ref and (path == ref or os.path.basename(path) == ref):
                    index = i
                    break
        if index is None:
            if view.enforcement_active and any(
                ref and (path == ref or os.path.basename(path) == ref)
                for path in all_files if path not in files
            ):
                return _failure(
                    "memdsl.mcp.file.v2", "unauthorized",
                    file_id=ref,
                    next_actions=[
                        "Use a trusted principal authorized for every declaration "
                        "in the requested source file."
                    ],
                )
            return _failure(
                schema, "not_found",
                file_id=ref,
                next_actions=["Read memdsl://files for valid file ids."],
            )
        path = files[index]
        try:
            content = open(path, "r", encoding="utf-8").read()
        except OSError as exc:
            return _failure(
                schema, "read_error",
                file_id=ref,
                error=str(exc),
            )
        return _success(
            "memdsl.mcp.file.v2" if view.enforcement_active else schema,
            file_id=str(index),
            path=os.path.basename(path) if view.enforcement_active else path,
            content=content,
        )


def _success(schema: str, status: str = "ok", **fields) -> dict:
    return {"ok": True, "schema_version": schema, "status": status, **fields}


def _failure(schema: str, status: str, **fields) -> dict:
    """Common prefix for failed MCP operations, followed by surface-specific fields."""
    return {"ok": False, "schema_version": schema, "status": status, **fields}


def _read_too_large(payload):
    return _failure(payload["schema_version"], "budget_limited", truncated=True,
                    completeness="incomplete", next_actions=["Increase max_bytes and retry."])


def _diagnostic_failure(schema: str, code: str, message: str, **fields) -> dict:
    return _failure(schema, code, error=code, details=[message], **fields)


def _invalid_request(schema: str, error: str, message: str, **fields) -> dict:
    return _failure(schema, "invalid", error=error, details=[message], **fields)


def _cursor_failure(schema, surface, exc):
    reuse = {
        "catalog": "Reuse the cursor only with the original filters, order, and representation.",
        "trace": "Reuse the cursor only with the original Trace request.",
        "list": "Reuse the cursor only with the original list filters.",
    }
    label = surface if surface == "list" else surface.title()
    action = f"Restart {label} pagination from the first page." if exc.code == "cursor_stale" else reuse[surface]
    return _diagnostic_failure(schema, exc.code, str(exc), next_actions=[action])


def _resolved_read(surface, schema, build, *args, **options):
    try:
        return build(*args, **options, schema_version=schema)
    except ValueError as exc:
        if surface == "list" and isinstance(exc, ResolvedCursorError):
            return _cursor_failure(schema, surface, exc)
        fields = {"next_actions": ["Correct the query budget and retry."]} if surface == "query" else {}
        return _invalid_request(schema, f"invalid_{surface}_request", str(exc), **fields)


def _automatic_review_ids(entries: Sequence[dict]) -> tuple:
    automatic, reviewed = set(), set()
    for entry in entries:
        proposal_id = entry.get("proposal_id")
        if not proposal_id:
            continue
        action = entry.get("action")
        if action == "approve" and str(entry.get("by", "")).startswith("policy:"):
            automatic.add(str(proposal_id))
        elif action == "post_review" and entry.get("verdict") in ("confirm", "flag"):
            reviewed.add(str(proposal_id))
    return automatic, reviewed


def _clamp_int(value, minimum: int, maximum: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))
