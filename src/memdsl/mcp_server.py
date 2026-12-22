"""FastMCP entrypoint for the memdsl memory server.

Requires the optional `mcp` extra:

    pip install memdsl[mcp]

Run over one or more workspaces of `.mem` files:

    memdsl-mcp --workspace ~/memory
    memdsl-mcp -w examples/alex -w examples/mira --inspect

Or register with an MCP client, e.g. Claude Code:

    claude mcp add memdsl -- memdsl-mcp --workspace ~/memory
"""

from __future__ import annotations

import argparse
from functools import wraps as _wraps
from inspect import signature as _signature
import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence

from memdsl.mcp_service import MemdslMCPService, TOOL_NAMES

SERVER_NAME = "memdsl"
SERVER_INSTRUCTIONS = (
    "memdsl serves agent memory written as .mem source files. Call "
    "memory_catalog at session start for bounded module/type/subject/status "
    "navigation. If the task identifies a known scope, pass it to memory_query "
    "and memory_check. Call memory_query with the task's key "
    "nouns and obey the layered contract: MUST items are active hard "
    "constraints, SHOULD items are active guidance, CONTEXT items are active "
    "assertions, and PROVISIONAL items are non-active, unconfirmed candidates "
    "that never carry MUST/SHOULD/CONTEXT/MISSING/compliance authority. "
    "In an explicitly enforced workspace, v2 envelopes distinguish no_match, "
    "provisional_only, quarantined, unauthorized, compiler_error, and stale "
    "cursor outcomes; never treat quarantine or an unreadable rule as absence. "
    "CONFLICT items must be surfaced to the user, and MISSING items are known "
    "gaps. A no_match result is a retry signal, not "
    "proof of absence: check search_trace for filter exclusions, re-query "
    "with retry_queries/vocabulary_suggestions, continue the Catalog cursor, or "
    "browse memory_list and the "
    "raw memdsl://file/{file_id} sources. If results only match a topic word "
    "or miss the requested action, retry with synonyms for the object and action "
    "in the same scope. Verify each hit against the original question. "
    "Use memory_trace for bounded explicit "
    "incoming/outgoing relation navigation; connectivity is not proof. Call "
    "memory_explain on a "
    "declaration id before citing it as evidence. Before returning or acting "
    "on a consequential draft, call memory_check; BLOCK forbids the draft and "
    "NEEDS_REVIEW is not approval. memory_propose always passes through the "
    "review gate. Pending proposals remain invisible. A deployment may grant "
    "write:auto, but only an explicitly opted-in candidate assertion with a "
    "trusted host client, verified workspace evidence, a matching policy, "
    "quota, and sampling approval can enter PROVISIONAL automatically. Never "
    "present pending or provisional memory as human-confirmed authority."
)


class _TransportService(MemdslMCPService):
    _transport_owned = True


READ_ONLY_TOOLS = (
    "memory_catalog", "memory_map", "memory_query", "memory_trace", "memory_check",
    "memory_types", "memory_explain", "memory_list", "memory_lint",
)
_READ_SCOPES = ("read:summary", "read:search")


class _ReadOnlyTransport(_TransportService):
    def __init__(self, workspace_paths):
        if isinstance(workspace_paths, (str, bytes)):
            raise ValueError("pass a sequence of workspace paths")
        super().__init__(workspace_paths, scopes=_READ_SCOPES, client_name="reader")

    @property
    def tool_names(self):
        return READ_ONLY_TOOLS


def build_read_only_server(workspace_paths: Sequence[str], *, parallel_reads: bool = False):
    """Build a dedicated MCP reader with a fixed tool and scope allowlist.

    Keep parallel reads disabled for hosts with thread-specific file access.
    A dedicated stdio process may opt in when all threads use one identity.
    """
    if type(parallel_reads) is not bool:
        raise ValueError("parallel_reads must be a boolean")
    service = _ReadOnlyTransport(workspace_paths)
    service._parallel_source_reads = parallel_reads
    return build_mcp_server(service=service)


def inspect_read_only(workspace_paths: Sequence[str]) -> dict:
    """Return metadata and diagnostics for the fixed read-only transport."""
    return inspection_payload(_ReadOnlyTransport(workspace_paths))


def build_mcp_server(service: Optional[MemdslMCPService] = None, **service_kwargs: Any):
    try:
        try:
            from mcp.server.mcpserver import MCPServer as FastMCP
        except ImportError:
            from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise RuntimeError(
            "MCP Python SDK is not installed. Install the optional extra, "
            "for example: pip install memdsl[mcp]"
        ) from exc

    svc = service or _TransportService(**service_kwargs)
    reader = isinstance(svc, _ReadOnlyTransport)
    instructions = SERVER_INSTRUCTIONS
    if reader:
        instructions = instructions.partition(" memory_propose ")[0] + (
            " Only source reads and checks are available. Proposal and review tools are disabled."
        )
    mcp = FastMCP(SERVER_NAME, instructions=instructions)
    # Older supported SDKs predate tool annotations. An injected service may
    # also override reads with host-defined side effects.
    read_options = {}
    if type(svc) in (_TransportService, _ReadOnlyTransport) and "annotations" in _signature(mcp.tool).parameters:
        from mcp.types import ToolAnnotations
        read_options["annotations"] = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    def json_resource(path, method, description):
        def read() -> str:
            return _json(getattr(svc, method)())
        mcp.resource(f"memdsl://{path}", name=f"memdsl_{path}",
                     description=description, mime_type="application/json")(read)

    json_resource("status", "status",
                  "memdsl workspace status: files, memory types, schemas, and scopes.")
    json_resource("map", "memory_map",
                  "Compact index of serviceable active and provisional lifecycle memory.")
    json_resource("catalog", "catalog",
                  "Bounded module/type/subject/status navigation Catalog.")
    json_resource("files", "list_files",
                  "List .mem source files with their file ids.")
    json_resource("types", "list_types",
                  "Loaded standard and domain memory types.")

    @mcp.resource("memdsl://file/{file_id}", mime_type="text/plain")
    def memdsl_file(file_id: str) -> str:
        """Raw .mem source for one file id (memory as source code)."""
        payload = svc.read_file(file_id)
        if not payload.get("ok"):
            return _json(payload)
        return str(payload.get("content", ""))

    def service_tool(method, *, positional=(), nullable=(), omit_false=(), read_only=False):
        """Bind the explicit wire signature to the independently overridable service."""
        def register(spec):
            if reader and spec.__name__ not in READ_ONLY_TOOLS:
                return spec
            signature = _signature(spec)

            @_wraps(spec)
            def invoke(*args, **kwargs):
                bound = signature.bind(*args, **kwargs)
                bound.apply_defaults()
                options = bound.arguments
                for key in omit_false:
                    if options[key] is False:
                        del options[key]
                for key in nullable:
                    options[key] = options[key] or None
                arguments = [options.pop(key) for key in positional]
                return getattr(svc, method)(*arguments, **options)

            return mcp.tool(name=spec.__name__, **(read_options if read_only else {}))(invoke)
        return register

    @service_tool("memory_map")
    def memory_map() -> dict:
        """Legacy v1 full Map retained for compatibility; prefer memory_catalog for bounded session-start navigation."""

    @service_tool("catalog", nullable=('module', 'subject', 'cursor'), read_only=True)
    def memory_catalog(
        module: str = "",
        types: Optional[List[str]] = None,
        subject: str = "",
        statuses: Optional[List[str]] = None,
        limit: int = 20,
        max_bytes: int = 8192,
        cursor: str = "",
        order: str = "asc",
        representation: str = "structured",
        scope: Optional[str] = None,
    ) -> dict:
        """Read bounded Catalog pages filtered by module, type, subject, exact scope or status."""

    @service_tool("query", positional=('query',),nullable=('subject',), read_only=True)
    def memory_query(
        query: str,
        kinds: Optional[List[str]] = None,
        types: Optional[List[str]] = None,
        subject: str = "",
        limit: int = 8,
        max_bytes: int = 16384,
        scope: Optional[str] = None,
    ) -> dict:
        """Query MUST/SHOULD/CONTEXT/PROVISIONAL/CONFLICT/MISSING. Pass an exact scope for project-specific retrieval."""

    @service_tool("trace", positional=('anchors',),nullable=('cursor',), read_only=True)
    def memory_trace(
        anchors: List[str],
        direction: str = "outgoing",
        relations: Optional[List[str]] = None,
        max_depth: int = 3,
        max_nodes: int = 20,
        max_edges: int = 40,
        max_bytes: int = 8192,
        cursor: str = "",
        include_provisional: bool = False,
        include_quarantined_metadata: bool = False,
    ) -> dict:
        """Traverse explicit relations with deterministic BFS and hard depth/node/edge/byte budgets; graph connectivity is not proof."""

    @service_tool("check", positional=('task', 'candidate'),nullable=('subject',), read_only=True)
    def memory_check(
        task: str,
        candidate: str,
        subject: str = "",
        scope: Optional[str] = None,
        exceptions: Optional[List[str]] = None,
        max_bytes: int = 16384,
    ) -> dict:
        """Preflight a proposed action or draft against applicable MUST constraints."""

    if getattr(svc, "intent_tools_enabled", False):
        @service_tool("bind_intent", positional=("task",), omit_false=("include_descriptions",), read_only=True)
        def memory_bind_intent(
            task: str, worlds: Optional[List[List[str]]] = None, request_id: str = "",
            no_activity: bool = False, out_of_scope: bool = False, include_descriptions: bool = False,
        ) -> dict:
            """List visible activity IDs for the task. Set include_descriptions=true to read their domain, action and object when interpreting IDs. With the same task and request_id, submit feasible lists of activities. Alternatives are separate lists. An empty list inside worlds means unknown. Set no_activity only for confirmed withdrawal of all work. Save the record for checking drafts."""

        @service_tool("check_record", positional=("task", "candidate"), read_only=True)
        def memory_check_record(task: str, candidate: str, record: Dict[str, Any]) -> dict:
            """Replay the complete record returned by memory_bind_intent on this task. Inspect status for allow, block or needs_review. Reuse the exact record for subsequent drafts."""

    @service_tool("list_types")
    def memory_types() -> dict:
        """List loaded domain memory types, runtime roles, capabilities, and required fields."""

    @service_tool("explain", positional=('id',), omit_false=("impact",), read_only=True)
    def memory_explain(id: str, max_bytes: int = 16384, impact: bool = False) -> dict:
        """Show evidence and relations. Set impact=true for revision history and downstream dependencies."""

    @service_tool("list_declarations", nullable=('kind', 'memory_type', 'subject', 'cursor'), read_only=True)
    def memory_list(
        kind: str = "",
        memory_type: str = "",
        subject: str = "",
        include_inactive: bool = False,
        limit: int = 100,
        max_bytes: int = 16384,
        cursor: str = "",
        include_quarantined_metadata: bool = True,
        scope: Optional[str] = None,
    ) -> dict:
        """Browse declarations filtered by memory type, subject or exact scope. Follow next_cursor on partial pages."""

    @service_tool("lint_workspace")
    def memory_lint() -> dict:
        """Lint the memory workspace and report diagnostics."""

    if reader:
        # Do not register queue operations or prompts, even temporarily.
        return mcp

    @service_tool("propose", positional=('source',))
    def memory_propose(source: str, reason: str = "") -> dict:
        """Submit one declaration to governed review. Pending writes stay invisible; narrowly opted-in candidate assertions may be policy-approved only from host-verified evidence."""

    @service_tool("list_proposals")
    def memory_review_list(status: str = "pending", limit: int = 50) -> dict:
        """List review proposals and routing metadata (pending/approved/rejected/all). High-risk, sampled, and superseding decisions remain human-reviewed."""

    @mcp.prompt(name="memdsl_task_brief")
    def memdsl_task_brief(task: str = "") -> str:
        """Brief an agent on how to use memdsl memory for a task."""
        return (
            "Start by calling memory_catalog for a bounded view of modules, "
            "types, subjects, and statuses. Continue next_cursor only with the "
            "same filters/order/representation. Then call memory_query with the "
            "task's key nouns. Treat MUST items as constraints you enforce "
            "even when they seem irrelevant, SHOULD items as guidance, and "
            "CONTEXT items as active assertions, and PROVISIONAL items as "
            "unconfirmed non-active candidates that cannot control behavior. "
            "Surface CONFLICT items to the "
            "user instead of resolving them silently, and state MISSING gaps "
            "rather than guessing. If a query returns no_match, do not "
            "conclude the memory is absent: check search_trace for filter "
            "exclusions and retry_queries/vocabulary_suggestions, continue or "
            "refine memory_catalog, or browse "
            "memory_list and the raw sources. Use memory_trace to follow "
            "bounded explicit relations, but never treat connectivity as proof. "
            "Call memory_explain before "
            "citing any declaration. Before returning a consequential draft, "
            "call memory_check and treat NEEDS_REVIEW as unresolved, not "
            "allowed.\n\n"
            f"Task: {task}"
        )

    @mcp.prompt(name="memdsl_write_declaration")
    def memdsl_write_declaration(fact: str = "") -> str:
        """Template for turning an observation into a lint-clean .mem proposal."""
        return (
            "Turn the observation below into ONE .mem declaration and submit "
            "it with memory_propose. Rules:\n"
            "- Call memory_types first. Pick a loaded standard or domain type "
            "whose runtime_role and required_fields match the observation.\n"
            "- Include a verbatim evidence quote from the source "
            "conversation; never invent or paraphrase quotes.\n"
            "- Use an existing symbol declaration as subject. Call "
            "memory_types to find types with runtime_role=symbol, then browse "
            "that type with memory_list; declare the symbol separately if needed.\n"
            "- If it replaces an existing declaration, add "
            "supersedes: <old_id> instead of contradicting it.\n"
            "- The declaration starts with the exact loaded type name, then "
            "a stable memory id and a field block. Do not invent a type that "
            "memory_types did not return.\n\n"
            f"Observation: {fact}"
        )

    return mcp


def inspection_payload(service: MemdslMCPService) -> dict:
    status = service.status()
    lint_result = service.lint_workspace()
    return {
        "ok": bool(status.get("ok") and lint_result.get("ok")),
        "server": SERVER_NAME,
        "tools": list(getattr(service, "tool_names", TOOL_NAMES)),
        "status": status,
        "lint": lint_result,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="memdsl-mcp",
        description="Run the memdsl memory MCP server (stdio)")
    parser.add_argument(
        "-w", "--workspace", action="append", default=[],
        help=".mem file or directory (repeatable; default: MEMDSL_WORKSPACE)")
    parser.add_argument(
        "--read-only", action="store_true",
        help="serve only the nine source read tools, without review operations or prompts")
    parser.add_argument(
        "--scopes", default="",
        help=("comma-separated scopes (default: read:summary,read:search,"
              "write:candidate; add write:auto explicitly for policy routing)"))
    parser.add_argument(
        "--intent-catalog", metavar="FILE",
        help="trusted host activity catalog for opt-in record binding and replay (requires read:search and host:intent)")
    parser.add_argument(
        "--client", default="",
        help=("host-authenticated client id used by review policy "
              "(default: MEMDSL_MCP_CLIENT or mcp-client)"))
    parser.add_argument(
        "--staging", default="",
        help="review-queue staging dir (default: <workspace>/.memdsl)")
    parser.add_argument(
        "--inspect", action="store_true",
        help="print status and lint results without starting the MCP transport")
    args = parser.parse_args(argv)

    workspaces = list(args.workspace)
    if not workspaces:
        env = os.getenv("MEMDSL_WORKSPACE", "")
        workspaces = [p for p in env.split(os.pathsep) if p.strip()]
    if not workspaces:
        print("no workspace given: pass --workspace or set MEMDSL_WORKSPACE",
              file=sys.stderr)
        return 2

    if args.read_only:
        if (args.intent_catalog or args.staging or args.client
                or (args.scopes and sorted(args.scopes.split(",")) != sorted(_READ_SCOPES))):
            print("read-only requires the fixed read scopes and no review or intent options",
                  file=sys.stderr)
            return 2
        try:
            if args.inspect:
                payload = inspect_read_only(workspaces)
                print(_json(payload))
                return 0 if payload["ok"] else 1
            server = build_read_only_server(workspaces, parallel_reads=os.name == "nt")
        except (OSError, ValueError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        server.run(transport="stdio")
        return 0

    try:
        intent_catalog = None
        if args.intent_catalog:
            with open(args.intent_catalog, encoding="utf-8") as handle:
                intent_catalog = json.load(handle)
            if not isinstance(intent_catalog, dict):
                raise ValueError("expected a JSON intent catalog object")
        service = _TransportService(
            workspaces,
            scopes=args.scopes or None,
            staging=args.staging or None,
            client_name=args.client or "",
            intent_catalog=intent_catalog,
        )
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.inspect:
        payload = inspection_payload(service)
        print(_json(payload))
        return 0 if payload["ok"] else 1

    # Dedicated Windows stdio reads use the process account. Embedded callers
    # keep their own thread identity and file access context.
    service._parallel_source_reads = os.name == "nt"
    try:
        server = build_mcp_server(service=service)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    server.run(transport="stdio")
    return 0


def _json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
