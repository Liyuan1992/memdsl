"""memdsl command-line interface.

    memdsl lint PATH...              lint memory source files
    memdsl map PATH...               compact per-module index of a workspace
    memdsl catalog PATH...           bounded module navigation pages
    memdsl trace PATH... ID          bounded relation graph traversal
    memdsl query PATH... -q TEXT     build an evidence pack for a query
    memdsl check PATH...             preflight a draft against MUST rules
    memdsl explain PATH... ID        show one declaration with relations
    memdsl review <action> PATH...   governed review routing and queue
    memdsl eval compliance PATH...   run constraint-compliance cases
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from typing import List

from memdsl import __version__
from memdsl.benchmark import (
    load_cases,
    render_benchmark_text,
    run_compliance_benchmark,
)
from memdsl.compliance import check_compliance
from memdsl.edge import (
    build_explicit_edge_catalog,
    confirm_edge_proposal,
    explain_explicit_edge,
    propose_edge_transition,
)
from memdsl.compiler import compile_workspace
from memdsl.graph import (
    TRACE_DEFAULT_MAX_BYTES,
    TRACE_DEFAULT_MAX_DEPTH,
    TRACE_DEFAULT_MAX_EDGES,
    TRACE_DEFAULT_MAX_NODES,
    TraceAnchorError,
    TraceCursorError,
    render_trace_text,
    trace_memory,
)
from memdsl.linter import has_errors, lint
from memdsl.model import Workspace
from memdsl.navigation import (
    CATALOG_DEFAULT_LIMIT,
    CATALOG_DEFAULT_MAX_BYTES,
    CatalogCursorError,
    build_memory_catalog,
)
from memdsl.parser import ParseError
from memdsl.query import (
    build_evidence_pack,
    build_memory_map,
    explain,
    render_memory_map_text,
)
from memdsl.policy import POLICY_FILENAME, PolicyError, ReviewPolicy, load_policy
from memdsl.review import AuditLogError, Proposal, ReviewStore, staging_dir_for
from memdsl.review_reporting import (
    proposal_review_metadata,
    record_post_review,
    review_digest,
    review_stats,
)
from memdsl.schema import SchemaError
from memdsl.serving import (
    DEFAULT_READ_MAX_BYTES,
    build_resolved_check,
    build_resolved_explain,
    build_resolved_query,
)
from memdsl.view import resolve_view


DEFAULT_REVIEW_POLICY = {
    "version": "memdsl.policy.v1",
    "default_route": "queue",
    "auto_merge_into": "auto-approved.mem",
    "sample_to_queue_percent": 10,
    "max_auto_approve_per_day": 0,
    "trusted_clients": [],
    "rules": [],
}


_REVIEW_SCHEMAS = {
    "list": "memdsl.review.list.v1",
    "show": "memdsl.review.show.v1",
    "audit": "memdsl.review.audit.v1",
    "digest": "memdsl.review.digest.v1",
    "stats": "memdsl.review.stats.v1",
}


def _review_summary(proposal: Proposal, review: dict) -> dict:
    """Flatten one proposal summary with its latest review metadata."""
    summary = proposal.summary()
    summary.update({
        "route": review.get("route", "legacy_unknown"),
        "rule": review.get("rule", "legacy_unknown"),
        "assessment_hash": review.get("assessment_hash", ""),
        "content_hash": review.get("content_hash", ""),
        "post_review_verdict": review.get("post_review_verdict", ""),
        "post_review_reason": review.get("post_review_reason", ""),
    })
    return summary


def _audit_invalid(args: argparse.Namespace, schema: str, exc: Exception) -> int:
    """Report a strict audit failure in the format the caller asked for."""
    if args.json:
        print(json.dumps({
            "schema_version": schema,
            "ok": False,
            "status": "audit_invalid",
            "error": "audit_invalid",
            "details": [str(exc)],
        }, indent=2, ensure_ascii=False))
    else:
        print(f"audit invalid: {exc}", file=sys.stderr)
    return 1


def _atomic_write_json(path: str, payload: object) -> None:
    """Durably replace one JSON file without exposing a partial policy."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=".policy-", suffix=".tmp", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load(paths: List[str]) -> Workspace:
    try:
        return Workspace.load(paths)
    except ParseError as e:
        print(f"parse error: {e}", file=sys.stderr)
        sys.exit(2)
    except SchemaError as e:
        print(f"schema error: {e}", file=sys.stderr)
        sys.exit(2)
    except OSError as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        sys.exit(2)


def main(argv: List[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="memdsl",
        description="Agent memory as normative source code.")
    parser.add_argument("--version", action="version",
                        version=f"memdsl {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_lint = sub.add_parser("lint", help="lint .mem files")
    p_lint.add_argument("paths", nargs="+", help=".mem files or directories")
    p_lint.add_argument("--strict", action="store_true",
                        help="exit non-zero on warnings too")
    p_lint.add_argument("--json", action="store_true", help="JSON output")

    p_map = sub.add_parser(
        "map", help="compact per-module index of a workspace")
    p_map.add_argument("paths", nargs="+", help=".mem files or directories")
    p_map.add_argument("--json", action="store_true", help="JSON output")

    p_catalog = sub.add_parser(
        "catalog", help="bounded module/type/subject/status navigation")
    p_catalog.add_argument("paths", nargs="+", help=".mem files or directories")
    p_catalog.add_argument("--module", help="restrict to one module")
    p_catalog.add_argument(
        "--type", action="append", dest="types",
        help="restrict to a memory type (repeatable)")
    p_catalog.add_argument("--subject", help="restrict to a subject symbol")
    p_catalog.add_argument(
        "--status", action="append", dest="statuses",
        help="restrict to a lifecycle status (repeatable)")
    p_catalog.add_argument("--limit", type=int, default=CATALOG_DEFAULT_LIMIT)
    p_catalog.add_argument(
        "--max-bytes", type=int, default=CATALOG_DEFAULT_MAX_BYTES,
        help="canonical compact UTF-8 JSON byte budget")
    p_catalog.add_argument("--cursor", help="opaque cursor from a prior page")
    p_catalog.add_argument("--order", choices=["asc", "desc"], default="asc")
    p_catalog.add_argument(
        "--representation", choices=["structured", "text"],
        help="payload representation (default: structured with --json, else text)")
    p_catalog.add_argument("--json", action="store_true", help="JSON envelope output")

    p_query = sub.add_parser("query", help="query memory into an evidence pack")
    p_query.add_argument("paths", nargs="+", help=".mem files or directories")
    p_query.add_argument("-q", "--query", required=True, help="query text")
    p_query.add_argument("--type", "--kind", action="append", dest="kinds",
                         help="restrict to memory type (repeatable; --kind is deprecated)")
    p_query.add_argument("--subject", help="restrict to a subject symbol")
    p_query.add_argument("--limit", type=int, default=8)
    p_query.add_argument("--max-bytes", type=int, default=DEFAULT_READ_MAX_BYTES)
    p_query.add_argument("--json", action="store_true", help="JSON output")

    p_trace = sub.add_parser(
        "trace", help="bounded deterministic relation graph traversal")
    p_trace.add_argument("paths", nargs="+", help=".mem files or directories")
    p_trace.add_argument("id", help="anchor declaration id (type:name or name)")
    p_trace.add_argument(
        "--anchor", action="append", default=[],
        help="additional anchor declaration id (repeatable)")
    direction = p_trace.add_mutually_exclusive_group()
    direction.add_argument(
        "--outgoing", action="store_const", const="outgoing", dest="direction")
    direction.add_argument(
        "--incoming", action="store_const", const="incoming", dest="direction")
    direction.add_argument(
        "--both", action="store_const", const="both", dest="direction")
    p_trace.set_defaults(direction="outgoing")
    p_trace.add_argument(
        "--relation", action="append", dest="relations",
        help="restrict to a relation name (repeatable)")
    p_trace.add_argument(
        "--depth", type=int, default=TRACE_DEFAULT_MAX_DEPTH,
        help="maximum BFS depth")
    p_trace.add_argument(
        "--max-nodes", type=int, default=TRACE_DEFAULT_MAX_NODES)
    p_trace.add_argument(
        "--max-edges", type=int, default=TRACE_DEFAULT_MAX_EDGES)
    p_trace.add_argument(
        "--max-bytes", type=int, default=TRACE_DEFAULT_MAX_BYTES,
        help="canonical compact UTF-8 JSON byte budget")
    p_trace.add_argument("--cursor", help="opaque cursor from a prior page")
    p_trace.add_argument(
        "--include-provisional", action="store_true",
        help="include candidate/provisional nodes without granting authority")
    p_trace.add_argument("--json", action="store_true", help="JSON envelope output")

    p_explain = sub.add_parser("explain", help="show one declaration")
    p_explain.add_argument("paths", nargs="+", help=".mem files or directories")
    p_explain.add_argument("id", help="declaration id (type:name or name)")
    p_explain.add_argument("--max-bytes", type=int, default=DEFAULT_READ_MAX_BYTES)
    p_explain.add_argument("--json", action="store_true", help="JSON output")

    p_types = sub.add_parser(
        "types", help="list loaded standard and domain memory types")
    p_types.add_argument("paths", nargs="+", help=".mem files or directories")
    p_types.add_argument("--json", action="store_true", help="JSON output")

    p_edge = sub.add_parser(
        "edge", help="experimental first-class explicit Edge workflow")
    edge_sub = p_edge.add_subparsers(dest="edge_action", required=True)

    def _edge_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("paths", nargs="+", help=".mem files or directories")
        p.add_argument("--staging",
                       help="staging dir (default: <workspace>/.memdsl)")

    edge_list = edge_sub.add_parser("list", help="list compiled explicit Edges")
    _edge_common(edge_list)
    edge_list.add_argument("--include-inactive", action="store_true")
    edge_list.add_argument("--relation")
    edge_list.add_argument("--json", action="store_true")

    edge_show = edge_sub.add_parser("show", help="show one explicit Edge")
    _edge_common(edge_show)
    edge_show.add_argument("id", help="stable Edge id")
    edge_show.add_argument("--json", action="store_true")

    edge_propose = edge_sub.add_parser(
        "propose", help="queue one explicit Edge or lifecycle event source file")
    _edge_common(edge_propose)
    edge_propose.add_argument("--source-file", required=True)
    edge_propose.add_argument("--reason", default="")

    edge_confirm = edge_sub.add_parser(
        "confirm", help="human-confirm one pending Edge proposal")
    _edge_common(edge_confirm)
    edge_confirm.add_argument("id", help="proposal id")
    edge_confirm.add_argument("--into")

    for action in ("dispute", "retract", "supersede"):
        edge_transition = edge_sub.add_parser(
            action, help=f"queue an append-only Edge {action} event")
        _edge_common(edge_transition)
        edge_transition.add_argument("id", help="stable Edge id")
        edge_transition.add_argument("--evidence-source", required=True)
        edge_transition.add_argument("--evidence-quote", required=True)
        edge_transition.add_argument("--reason", default="")
        edge_transition.add_argument("--event-id", default="")
        edge_transition.add_argument("--event-at", default="")
        if action == "supersede":
            edge_transition.add_argument("--replacement", required=True)

    p_check = sub.add_parser(
        "check", help="preflight a proposed action or draft against MUST rules")
    p_check.add_argument("paths", nargs="+", help=".mem files or directories")
    p_check.add_argument("-t", "--task", required=True,
                         help="task or action being attempted")
    candidate = p_check.add_mutually_exclusive_group(required=True)
    candidate.add_argument("-c", "--candidate",
                           help="candidate action, answer, or draft text")
    candidate.add_argument("--candidate-file",
                           help="read candidate text from a UTF-8 file")
    p_check.add_argument("--subject", help="explicit subject symbol")
    p_check.add_argument("--scope", help="explicit constraint scope")
    p_check.add_argument("--exception", action="append", default=[],
                         dest="exceptions",
                         help="assert an allowed exception (repeatable)")
    p_check.add_argument("--json", action="store_true", help="JSON output")
    p_check.add_argument("--max-bytes", type=int, default=DEFAULT_READ_MAX_BYTES)

    p_review = sub.add_parser(
        "review", help="governed review queue and policy routing")
    rsub = p_review.add_subparsers(dest="action", required=True)

    def _review_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("paths", nargs="+", help=".mem files or directories")
        p.add_argument("--staging",
                       help="staging dir (default: <workspace>/.memdsl)")

    r_list = rsub.add_parser("list", help="list proposals")
    _review_common(r_list)
    r_list.add_argument("--status", default="pending",
                        choices=["pending", "approved", "rejected", "all"])
    r_list.add_argument("--json", action="store_true", help="JSON output")

    r_show = rsub.add_parser("show", help="show one proposal with its source")
    _review_common(r_show)
    r_show.add_argument("id", help="proposal id")
    r_show.add_argument("--json", action="store_true", help="JSON output")

    r_approve = rsub.add_parser(
        "approve", help="approve a proposal and merge it into a .mem file")
    _review_common(r_approve)
    r_approve.add_argument("id", help="proposal id")
    r_approve.add_argument("--into",
                           help="target .mem file (default: <workspace>/approved.mem)")
    r_approve.add_argument("--force", action="store_true",
                           help="merge even if re-validation reports errors")

    r_reject = rsub.add_parser("reject", help="reject a proposal")
    _review_common(r_reject)
    r_reject.add_argument("id", help="proposal id")
    r_reject.add_argument("--reason", default="", help="why it was rejected")

    r_policy = rsub.add_parser(
        "policy", help="initialize, inspect, and validate review policy")
    policy_sub = r_policy.add_subparsers(dest="policy_action", required=True)
    rp_init = policy_sub.add_parser(
        "init", help="write a safe disabled policy.json template")
    _review_common(rp_init)
    rp_init.add_argument(
        "--force", action="store_true", help="replace an existing policy.json")
    rp_show = policy_sub.add_parser("show", help="show the current review policy")
    _review_common(rp_show)
    rp_show.add_argument("--json", action="store_true", help="JSON output")
    rp_validate = policy_sub.add_parser(
        "validate", help="validate policy, registry kinds, and target boundary")
    _review_common(rp_validate)

    r_digest = rsub.add_parser(
        "digest", help="review pending, sampled, auto-approved, and flagged writes")
    _review_common(r_digest)
    r_digest.add_argument("--since", help="inclusive ISO-8601 audit timestamp")
    r_digest.add_argument("--json", action="store_true", help="JSON output")

    r_stats = rsub.add_parser(
        "stats", help="replay review routing and human-quality metrics")
    _review_common(r_stats)
    r_stats.add_argument("--json", action="store_true", help="JSON output")

    r_audit = rsub.add_parser(
        "audit", help="record human confirm/flag for a policy auto-approval")
    _review_common(r_audit)
    r_audit.add_argument("id", help="auto-approved proposal id")
    r_audit.add_argument(
        "--verdict", required=True, choices=["confirm", "flag"])
    r_audit.add_argument("--reason", default="", help="human review reason")
    r_audit.add_argument("--json", action="store_true", help="JSON output")

    p_eval = sub.add_parser("eval", help="run reproducible evaluation suites")
    esub = p_eval.add_subparsers(dest="eval_kind", required=True)
    e_compliance = esub.add_parser(
        "compliance", help="run constraint-compliance benchmark cases")
    e_compliance.add_argument("paths", nargs="+",
                              help=".mem files or directories")
    e_compliance.add_argument("--cases", required=True,
                              help="JSONL compliance case file")
    e_compliance.add_argument("--json", action="store_true", help="JSON output")

    args = parser.parse_args(argv)

    if args.command == "lint":
        ws = _load(args.paths)
        diags = lint(ws)
        errors = sum(1 for d in diags if d.severity == "error")
        warnings = sum(1 for d in diags if d.severity == "warning")
        failed = has_errors(diags) or bool(args.strict and warnings)
        if args.json:
            payload = {
                "schema_version": (
                    "memdsl.lint.explicit-edge.experimental.v1"
                    if ws.explicit_edges_enabled else "memdsl.lint.v1"),
                "ok": not failed,
                "status": (
                    "errors" if errors
                    else "strict_warnings" if failed else "ok"),
                "strict": bool(args.strict),
                "declarations": len(ws.declarations),
                "errors": errors,
                "warnings": warnings,
                "diagnostics": [
                    {
                        "code": d.code,
                        "severity": d.severity,
                        "message": d.message,
                        "file": d.file,
                        "line": d.line,
                        "decl_id": d.decl_id,
                    }
                    for d in diags
                ],
            }
            if ws.explicit_edges_enabled:
                payload["explicit_edges"] = len(ws.explicit_edges)
                payload["edge_events"] = len(ws.edge_events)
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 1 if failed else 0
        for d in diags:
            print(d.render())
        if ws.explicit_edges_enabled:
            print(
                f"\n{len(ws.declarations)} declarations, "
                f"{len(ws.explicit_edges)} explicit Edge(s), "
                f"{len(ws.edge_events)} Edge event(s), "
                f"{errors} error(s), {warnings} warning(s)")
        else:
            print(f"\n{len(ws.declarations)} declarations, "
                  f"{errors} error(s), {warnings} warning(s)")
        return 1 if failed else 0

    if args.command == "map":
        ws = _load(args.paths)
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        if view.enforcement_active:
            payload = {
                "schema_version": "memdsl.map.v2",
                "status": "unsupported_view",
                "view": view.envelope(include_diagnostics=False),
                "next_actions": [
                    "Use memdsl catalog/query/trace/explain for quarantine-aware reads."
                ],
            }
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 2
        map_data = build_memory_map(compiled)
        if args.json:
            print(json.dumps(
                {"schema_version": "memdsl.map.v1", **map_data},
                indent=2, ensure_ascii=False))
        else:
            print(render_memory_map_text(map_data))
        return 0

    if args.command == "catalog":
        ws = _load(args.paths)
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        catalog_schema = (
            "memdsl.catalog.v2" if view.enforcement_active
            else "memdsl.catalog.v1")
        representation = args.representation or (
            "structured" if args.json else "text")
        try:
            payload = build_memory_catalog(
                view if view.enforcement_active else compiled,
                module=args.module,
                types=args.types,
                subject=args.subject,
                statuses=args.statuses,
                limit=args.limit,
                max_bytes=args.max_bytes,
                cursor=args.cursor,
                order=args.order,
                representation=representation,
            )
        except CatalogCursorError as exc:
            error = {
                "schema_version": catalog_schema,
                "status": exc.code,
                "error": exc.code,
                "details": [str(exc)],
            }
            if args.json:
                print(json.dumps(error, indent=2, ensure_ascii=False))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        except ValueError as exc:
            if args.json:
                print(json.dumps({
                    "schema_version": catalog_schema,
                    "status": "invalid",
                    "error": "invalid_catalog_request",
                    "details": [str(exc)],
                }, indent=2, ensure_ascii=False))
            else:
                print(f"invalid catalog request: {exc}", file=sys.stderr)
            return 2
        if args.json or representation == "structured":
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(payload["rendered_text"])
        return 0

    if args.command == "query":
        ws = _load(args.paths)
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        if view.enforcement_active:
            try:
                payload = build_resolved_query(
                    view,
                    args.query,
                    kinds=args.kinds,
                    subject=args.subject,
                    limit=args.limit,
                    max_bytes=args.max_bytes,
                )
            except ValueError as exc:
                print(f"invalid query request: {exc}", file=sys.stderr)
                return 2
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0 if payload["status"] in {"ok", "provisional_only"} else 1
        pack = build_evidence_pack(ws, args.query, kinds=args.kinds,
                                   subject=args.subject, limit=args.limit)
        print(pack.render_json() if args.json else pack.render_text())
        return 0

    if args.command == "trace":
        ws = _load(args.paths)
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        trace_schema = (
            "memdsl.trace.v2" if view.enforcement_active
            else "memdsl.trace.v1")
        try:
            payload = trace_memory(
                view if view.enforcement_active else compiled,
                [args.id] + list(args.anchor or []),
                direction=args.direction,
                relations=args.relations,
                max_depth=args.depth,
                max_nodes=args.max_nodes,
                max_edges=args.max_edges,
                max_bytes=args.max_bytes,
                cursor=args.cursor,
                include_provisional=args.include_provisional,
            )
        except TraceCursorError as exc:
            error = {
                "schema_version": trace_schema,
                "status": exc.code,
                "error": exc.code,
                "details": [str(exc)],
            }
            if args.json:
                print(json.dumps(error, indent=2, ensure_ascii=False))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        except TraceAnchorError as exc:
            error = {
                "schema_version": trace_schema,
                "status": exc.code,
                "error": exc.code,
                "details": [str(exc)],
            }
            if args.json:
                print(json.dumps(error, indent=2, ensure_ascii=False))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        except ValueError as exc:
            if args.json:
                print(json.dumps({
                    "schema_version": trace_schema,
                    "status": "invalid",
                    "error": "invalid_trace_request",
                    "details": [str(exc)],
                }, indent=2, ensure_ascii=False))
            else:
                print(f"invalid trace request: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(payload, indent=2, ensure_ascii=False)
              if args.json else render_trace_text(payload))
        return 0 if payload.get("ok", True) else 1

    if args.command == "edge":
        ws = _load(args.paths)
        compiled = compile_workspace(ws, paths=args.paths)
        if args.edge_action == "list":
            try:
                payload = build_explicit_edge_catalog(
                    compiled,
                    include_inactive=args.include_inactive,
                    relation=args.relation,
                )
            except ValueError as exc:
                print(f"invalid edge request: {exc}", file=sys.stderr)
                return 2
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                for edge in payload["edges"]:
                    print(
                        f"{edge['id']}  [{edge['lifecycle']['status']}]  "
                        f"{edge['source']} --{edge['relation']}--> {edge['target']}")
                print(f"\n{payload['total']} explicit Edge(s)")
            return 0
        if args.edge_action == "show":
            payload = explain_explicit_edge(compiled, args.id)
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            elif payload.get("ok"):
                edge = payload["edge"]
                print(
                    f"{edge['id']}\n  {edge['source']} --{edge['relation']}--> "
                    f"{edge['target']}\n  lifecycle: "
                    f"{json.dumps(edge['lifecycle'], ensure_ascii=False)}\n  "
                    f"authoritative_graph: {edge['authoritative_graph']}")
            else:
                print(f"edge not found: {args.id}", file=sys.stderr)
            return 0 if payload.get("ok") else 1

        store = ReviewStore(staging_dir_for(args.paths, args.staging))
        if args.edge_action == "propose":
            try:
                with open(args.source_file, "r", encoding="utf-8") as handle:
                    source = handle.read()
                policy = load_policy(store.staging_dir, registry=ws.registry)
                result = store.submit(
                    args.paths,
                    source,
                    reason=args.reason,
                    client="memdsl-cli",
                    policy=policy,
                    context=None,
                    write_auto_granted=False,
                )
            except (OSError, PolicyError, AuditLogError) as exc:
                print(f"edge propose failed: {exc}", file=sys.stderr)
                return 1
            if not result.get("ok"):
                print("edge propose failed: invalid", file=sys.stderr)
                for error in result.get("errors", []):
                    print(f"  error[{error['code']}] {error['message']}", file=sys.stderr)
                return 1
            print(
                f"queued {result['proposal_id']}: {result['declaration_id']} "
                f"({result.get('reason_codes', ['human_review_required'])[0]})")
            return 0
        if args.edge_action == "confirm":
            into = args.into
            if not into:
                first = os.path.abspath(args.paths[0])
                base = first if os.path.isdir(first) else os.path.dirname(first)
                into = os.path.join(base, "edges.mem")
            result = confirm_edge_proposal(store, args.id, ws, into)
            if not result.get("ok"):
                print(f"edge confirm failed: {result.get('status')}", file=sys.stderr)
                return 1
            print(
                f"confirmed {result['proposal_id']}: {result['declaration_id']} "
                f"-> {result['merged_into']}")
            return 0
        if args.edge_action in {"dispute", "retract", "supersede"}:
            result = propose_edge_transition(
                store,
                args.paths,
                args.id,
                args.edge_action,
                evidence_source=args.evidence_source,
                evidence_quote=args.evidence_quote,
                reason=args.reason,
                client="memdsl-cli",
                event_id=args.event_id,
                event_at=args.event_at,
                replacement=getattr(args, "replacement", ""),
            )
            if not result.get("ok"):
                print(f"edge {args.edge_action} failed: invalid", file=sys.stderr)
                for error in result.get("errors", []):
                    print(f"  error[{error['code']}] {error['message']}", file=sys.stderr)
                return 1
            print(
                f"queued {args.edge_action} {result['proposal_id']}: "
                f"{result['declaration_id']}")
            return 0

    if args.command == "explain":
        ws = _load(args.paths)
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        if view.enforcement_active:
            try:
                payload = build_resolved_explain(
                    view, args.id, max_bytes=args.max_bytes)
            except ValueError as exc:
                print(f"invalid explain request: {exc}", file=sys.stderr)
                return 2
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0 if payload.get("ok") else 1
        if args.json:
            service_payload = {
                "schema_version": "memdsl.explain.v1",
                "rendered_text": explain(compiled, args.id),
            }
            print(json.dumps(service_payload, indent=2, ensure_ascii=False))
        else:
            print(explain(compiled, args.id))
        return 0

    if args.command == "types":
        ws = _load(args.paths)
        items = [descriptor.as_dict() for descriptor in ws.registry.descriptors()]
        if args.json:
            payload = {
                "schema_version": (
                    "memdsl.types.explicit-edge.experimental.v1"
                    if ws.explicit_edges_enabled else "memdsl.types.v1"),
                "schema_files": list(ws.registry.schema_files),
                "types": items,
            }
            if ws.explicit_edges_enabled:
                payload["edge_relations"] = [
                    descriptor.as_dict()
                    for descriptor in ws.registry.edge_relation_descriptors()
                ]
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            for item in items:
                required = ",".join(item["required_fields"]) or "-"
                capabilities = ",".join(item["capabilities"]) or "-"
                print(
                    f"{item['name']}  role={item['runtime_role']}  "
                    f"required={required}  capabilities={capabilities}")
            if ws.explicit_edges_enabled:
                print("\nexplicit Edge relations:")
                for relation in ws.registry.edge_relation_descriptors():
                    print(
                        f"{relation.name}  stability={relation.stability}  "
                        f"source={relation.source}")
        return 0

    if args.command == "check":
        ws = _load(args.paths)
        candidate_text = args.candidate
        if args.candidate_file:
            try:
                with open(args.candidate_file, "r", encoding="utf-8") as handle:
                    candidate_text = handle.read()
            except OSError as exc:
                print(f"cannot read candidate: {exc}", file=sys.stderr)
                return 2
        if not str(args.task or "").strip() or not str(candidate_text or "").strip():
            print("task and candidate must both be non-empty", file=sys.stderr)
            return 2
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        if view.enforcement_active:
            try:
                payload = build_resolved_check(
                    view,
                    args.task,
                    candidate_text,
                    subject=args.subject,
                    scope=args.scope,
                    exceptions=args.exceptions,
                    max_bytes=args.max_bytes,
                )
            except ValueError as exc:
                print(f"invalid check request: {exc}", file=sys.stderr)
                return 2
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            verdict = payload.get(
                "verdict",
                payload.get("compliance_pack", {}).get("verdict", "needs_review"),
            )
            return {"allow": 0, "block": 1, "needs_review": 2}.get(
                verdict, 2)
        pack = check_compliance(
            compiled, args.task, candidate_text,
            subject=args.subject,
            scope=args.scope,
            exceptions=args.exceptions,
        )
        print(pack.render_json() if args.json else pack.render_text())
        return {"allow": 0, "block": 1, "needs_review": 2}[pack.verdict]

    if args.command == "review":
        return _review(args)

    if args.command == "eval" and args.eval_kind == "compliance":
        ws = _load(args.paths)
        try:
            cases = load_cases(args.cases)
        except (OSError, ValueError) as exc:
            print(f"cannot load compliance cases: {exc}", file=sys.stderr)
            return 2
        report = run_compliance_benchmark(ws, cases)
        print(json.dumps(report, indent=2, ensure_ascii=False)
              if args.json else render_benchmark_text(report))
        return 0 if report["status"] == "passed" else 1

    return 2


def _review(args: argparse.Namespace) -> int:
    store = ReviewStore(staging_dir_for(args.paths, args.staging))

    if args.action == "policy":
        policy_path = os.path.join(store.staging_dir, POLICY_FILENAME)
        if args.policy_action == "init":
            if os.path.exists(policy_path) and not args.force:
                print(
                    f"policy already exists: {policy_path} (use --force to replace)",
                    file=sys.stderr,
                )
                return 1
            # Construct first so a programming error cannot write an invalid
            # template. The file is intentionally plain JSON with no comments.
            ReviewPolicy.from_dict(DEFAULT_REVIEW_POLICY)
            _atomic_write_json(policy_path, DEFAULT_REVIEW_POLICY)
            print(f"initialized disabled review policy: {policy_path}")
            print(
                "automatic approval remains disabled. Add auto_approvable to "
                "an explicit domain type, configure trusted_clients and an "
                "exact kind rule, set a positive daily limit, then grant "
                "write:auto in the host."
            )
            return 0

        try:
            ws = _load(args.paths)
            policy = load_policy(store.staging_dir, registry=ws.registry)
            if policy is None:
                print(
                    f"no policy at {policy_path}; all proposals require human review",
                    file=sys.stderr,
                )
                return 1 if args.policy_action == "validate" else 0
            target = store.validate_policy_target(policy, args.paths)
        except (PolicyError, OSError, ValueError) as exc:
            print(f"policy invalid: {exc}", file=sys.stderr)
            return 1

        disabled_reasons = []
        if policy.max_auto_approve_per_day == 0:
            disabled_reasons.append("max_auto_approve_per_day_is_zero")
        if not policy.trusted_clients:
            disabled_reasons.append("trusted_clients_empty")
        if not policy.rules:
            disabled_reasons.append("rules_empty")
        payload = {
            **policy.as_config_dict(),
            "source_hash": policy.source_hash,
            "policy_path": policy_path,
            "resolved_auto_merge_into": target,
            "automation_disabled_reasons": disabled_reasons,
        }
        if args.policy_action == "show":
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(_render_policy(payload))
            return 0
        print(f"policy valid: {policy_path}")
        print(f"source_hash: {policy.source_hash}")
        print(f"auto_merge_into: {target}")
        if disabled_reasons:
            print("automation disabled: " + ", ".join(disabled_reasons))
        return 0

    if args.action in ("digest", "stats", "audit"):
        try:
            entries = store.audit_entries(strict=True)
        except AuditLogError as exc:
            return _audit_invalid(args, _REVIEW_SCHEMAS[args.action], exc)

        if args.action == "digest":
            try:
                report = review_digest(entries, since=args.since)
            except (TypeError, ValueError) as exc:
                print(f"cannot build digest: {exc}", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
            else:
                print(_render_review_digest(report))
            if args.since is None:
                try:
                    store.record_audit(
                        "digest",
                        cursor_source=report["cursor_source"],
                        since=report["since"],
                        through=report["through"],
                        counts=report["counts"],
                    )
                except (AuditLogError, ValueError) as exc:
                    print(f"cannot record digest cursor: {exc}", file=sys.stderr)
                    return 1
            return 0

        if args.action == "stats":
            try:
                report = review_stats(entries)
            except (TypeError, ValueError) as exc:
                print(f"cannot replay review stats: {exc}", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
            else:
                print(_render_review_stats(report))
            return 0

        try:
            result = record_post_review(
                store,
                args.id,
                verdict=args.verdict,
                reason=args.reason,
            )
        except (AuditLogError, TypeError, ValueError) as exc:
            if args.json:
                print(json.dumps({
                    "schema_version": _REVIEW_SCHEMAS["audit"],
                    "ok": False,
                    "status": "post_review_failed",
                    "error": "post_review_failed",
                    "details": [str(exc)],
                }, indent=2, ensure_ascii=False))
            else:
                print(f"post-review failed: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({
                "schema_version": _REVIEW_SCHEMAS["audit"],
                **result,
            }, indent=2, ensure_ascii=False))
            return 0 if result["ok"] else 1
        if not result["ok"]:
            print(f"post-review failed: {result['status']}", file=sys.stderr)
            return 1
        print(
            f"recorded {result['verdict']} for {result['proposal_id']} "
            f"(assessment {result['assessment_hash']})"
        )
        if result.get("next_action"):
            print("next action: " + result["next_action"])
        return 0

    if args.action == "list":
        try:
            metadata = proposal_review_metadata(store.audit_entries(strict=True))
        except AuditLogError as exc:
            return _audit_invalid(args, _REVIEW_SCHEMAS["list"], exc)
        proposals = store.list(status=args.status)
        if args.json:
            print(json.dumps({
                "schema_version": _REVIEW_SCHEMAS["list"],
                "ok": True,
                "status": "ok",
                "filter": args.status,
                "proposals_dir": store.proposals_dir,
                "total": len(proposals),
                "proposals": [
                    _review_summary(p, metadata.get(p.id, {}))
                    for p in proposals
                ],
            }, indent=2, ensure_ascii=False))
            return 0
        if not proposals:
            print(f"no {args.status} proposals in {store.proposals_dir}")
            return 0
        for p in proposals:
            info = p.summary()
            line = f"{p.id}  [{p.status}]  {info['declaration']}"
            if p.reason:
                line += f"  -- {p.reason}"
            review = metadata.get(p.id, {})
            if review:
                line += f"  route={review.get('route', 'legacy_unknown')}"
                if review.get("rule"):
                    line += f" rule={review['rule']}"
                if review.get("post_review_verdict"):
                    line += f" post_review={review['post_review_verdict']}"
            print(line)
        print(f"\n{len(proposals)} proposal(s)")
        return 0

    if args.action == "show":
        p = store.get(args.id)
        if p is None:
            if args.json:
                print(json.dumps({
                    "schema_version": _REVIEW_SCHEMAS["show"],
                    "ok": False,
                    "status": "not_found",
                    "error": "proposal_not_found",
                    "details": [args.id],
                }, indent=2, ensure_ascii=False))
            else:
                print(f"proposal '{args.id}' not found", file=sys.stderr)
            return 1
        try:
            review = proposal_review_metadata(
                store.audit_entries(strict=True)).get(p.id, {})
        except AuditLogError as exc:
            return _audit_invalid(args, _REVIEW_SCHEMAS["show"], exc)
        if args.json:
            print(json.dumps({
                "schema_version": _REVIEW_SCHEMAS["show"],
                "ok": True,
                "status": "ok",
                "proposal": _review_summary(p, review),
                "source": p.source,
            }, indent=2, ensure_ascii=False))
            return 0
        for key, value in p.summary().items():
            if value:
                print(f"{key}: {value}")
        for key in (
                "route", "rule", "assessment_hash", "content_hash",
                "post_review_verdict", "post_review_reason"):
            if review.get(key):
                print(f"{key}: {review[key]}")
        print("\n" + p.source.rstrip())
        return 0

    if args.action == "approve":
        ws = _load(args.paths)
        into = args.into
        if not into:
            first = os.path.abspath(args.paths[0])
            base = first if os.path.isdir(first) else os.path.dirname(first)
            into = os.path.join(base, "approved.mem")
        result = store.approve(args.id, ws, into, force=args.force)
        if not result["ok"]:
            print(f"approve failed: {result['status']}", file=sys.stderr)
            for e in result.get("errors", []):
                print(f"  error[{e['code']}] {e['message']}", file=sys.stderr)
            if result.get("hint"):
                print(f"  hint: {result['hint']}", file=sys.stderr)
            return 1
        print(f"approved {result['proposal_id']}: {result['declaration_id']} "
              f"-> {result['merged_into']}")
        for w in result.get("warnings", []):
            print(f"  warning[{w['code']}] {w['message']}")
        return 0

    if args.action == "reject":
        result = store.reject(args.id, reason=args.reason)
        if not result["ok"]:
            print(f"reject failed: {result['status']}", file=sys.stderr)
            return 1
        print(f"rejected {result['proposal_id']}")
        return 0

    return 2


def _render_policy(payload: dict) -> str:
    lines = [
        f"policy: {payload['policy_path']}",
        f"version: {payload['version']}",
        f"source_hash: {payload['source_hash']}",
        f"target: {payload['resolved_auto_merge_into']}",
        f"sample_to_queue_percent: {payload['sample_to_queue_percent']}",
        f"max_auto_approve_per_day: {payload['max_auto_approve_per_day']}",
        "trusted_clients: " + (
            ", ".join(payload["trusted_clients"]) or "(none)"),
        f"rules: {len(payload['rules'])}",
    ]
    for rule in payload["rules"]:
        lines.append(
            f"- {rule['name']} -> {rule['route']} "
            f"kind={','.join(rule['match']['kind'])}")
    disabled = payload["automation_disabled_reasons"]
    lines.append(
        "automation: disabled (" + ", ".join(disabled) + ")"
        if disabled else "automation: policy-configured (host still needs write:auto)"
    )
    return "\n".join(lines)


def _render_review_digest(report: dict) -> str:
    counts = report["counts"]
    lines = [
        f"review digest since {report['since'] or '(beginning)'} "
        f"through {report['through'] or '(no events)'}",
        (
            f"pending={counts['pending']} sampled={counts['sampled_queue']} "
            f"auto={counts['auto_approvals']} "
            f"unaudited={counts['unaudited_auto_approvals']} "
            f"flags={counts['latest_flags']} "
            f"revision_needed={counts['revision_needed']}"
        ),
    ]
    if report["attention"]:
        lines.append("")
        lines.append("ATTENTION")
        for item in report["attention"]:
            lines.append(
                f"{item['priority']}. [{item['attention_type']}] "
                f"{item['proposal_id']} {item.get('declaration_id', '')}".rstrip())
            if item.get("next_action"):
                lines.append(f"   next: {item['next_action']}")
    else:
        lines.extend(["", "ATTENTION", "- (none)"])
    return "\n".join(lines)


def _render_review_stats(report: dict) -> str:
    totals = report["totals"]
    lines = [
        "review stats",
        (
            f"proposed={totals['proposed']} queued={totals['queued']} "
            f"shadow={totals['would_auto_approve_shadow']} "
            f"auto={totals['auto_approved']} no_op={totals['no_op']} "
            f"confirmed={totals['post_review_confirmed']} "
            f"flagged={totals['post_review_flagged']}"
        ),
    ]
    if report["groups"]:
        lines.append("")
        lines.append("GROUPS")
        for group in report["groups"]:
            lines.append(
                f"- {group['kind']} role={group['runtime_role']} "
                f"rule={group['rule']} client={group['client']} "
                f"proposed={group['proposed']} queued={group['queued']} "
                f"auto={group['auto_approved']} "
                f"confirm_rate={group['confirmation_rate']:.3f} "
                f"flag_rate={group['flag_rate']:.3f}"
            )
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
