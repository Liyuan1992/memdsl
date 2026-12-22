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
    memdsl eval retrieval PATH...    run layered retrieval cases
    memdsl audit PATH...             inspect coverage and dependent records
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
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
from memdsl.review import (
    AuditLogError, Proposal, ReviewStore, _atomic_output, review_fingerprint, staging_dir_for,
)
from memdsl.review_reporting import (
    REVIEW_FIELDS as _REVIEW_FIELDS,
    proposal_summary,
    proposal_review_metadata,
    record_post_review,
    review_digest,
    review_stats,
)
from memdsl.schema import SchemaError
from memdsl.serving import (
    DEFAULT_READ_MAX_BYTES,
    _validated_bytes,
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


_VERDICT_EXIT = {"allow": 0, "block": 1, "needs_review": 2}


def _review_summary(proposal: Proposal, review: dict) -> dict:
    """Flatten one proposal summary with its latest review metadata."""
    return proposal_summary(proposal, review, fields=_REVIEW_FIELDS)


def _json_text(payload: object) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _failure(message: str, code: int = 1) -> int:
    print(message, file=sys.stderr)
    return code


def _legacy_output(args, text, verdict=None):
    """Preserve v1 text/JSON by default. An explicit limit never splits a rule."""
    if args.explicit_budget and len(text.encode("utf-8")) > args.max_bytes:
        if args.json:
            text = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
        if len(text.encode("utf-8")) > args.max_bytes:
            result = {"ok": False, "status": "budget_limited", "truncated": True}
            if verdict is not None:
                result["verdict"] = "block" if verdict == "block" else "needs_review"
            print(_json_text(result) if args.json else
                  result.get("verdict", "budget_limited") + " - increase --max-bytes")
            return _VERDICT_EXIT.get(result.get("verdict"), 1)
    print(text)
    return _VERDICT_EXIT.get(verdict, 0)


def _request_error(args, status, detail, message, *, error=None, schema=None, code=1):
    """Preserve navigation and review error envelopes and their text forms."""
    if not args.json:
        return _failure(message, code)
    if schema is None:
        payload = {"schema_version": f"memdsl.review.{args.action}.v1", "ok": False}
    else:
        payload = {"schema_version": schema}
    payload.update(status=status, error=error or status, details=[str(detail)])
    print(_json_text(payload))
    return code


def _options(args, *names):
    return {name: getattr(args, name) for name in names}


def _merge_target(args, filename):
    if args.into:
        return args.into
    path = os.path.abspath(args.paths[0])
    return os.path.join(path if os.path.isdir(path) else os.path.dirname(path), filename)


def _invalid_write(label, result, status, *, include_hint=False):
    print(f"{label} failed: {status}", file=sys.stderr)
    for error in result.get("errors", []):
        print(f"  error[{error['code']}] {error['message']}", file=sys.stderr)
    if include_hint and result.get("hint"):
        print(f"  hint: {result['hint']}", file=sys.stderr)
    return 1


def _resolved(command, builder, *inputs, **options):
    try:
        payload = builder(*inputs, **options)
    except ValueError as exc:
        return _failure(f"invalid {command} request: {exc}", 2)
    print(_json_text(payload))
    if command == "query":
        return 0 if payload["status"] in {"ok", "provisional_only"} else 1
    if command == "check":
        verdict = payload.get("verdict", payload.get("compliance_pack", {}).get("verdict"))
        return _VERDICT_EXIT.get(verdict, 2)
    return 0 if payload.get("ok") else 1


def _atomic_write_json(path: str, payload: object) -> None:
    """Durably replace one JSON file without exposing a partial policy."""
    with _atomic_output(path, prefix=".policy-", text=True) as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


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

    workspace = argparse.ArgumentParser(add_help=False)
    workspace.add_argument("paths", nargs="+", help=".mem files or directories")
    staged = argparse.ArgumentParser(add_help=False, parents=[workspace])
    staged.add_argument("--staging", help="staging dir (default: <workspace>/.memdsl)")

    def command(group, name, description, parent=workspace):
        return group.add_parser(name, parents=[parent], help=description)

    def subgroup(group, name, description, dest):
        parser = group.add_parser(name, help=description)
        return parser.add_subparsers(dest=dest, required=True)

    def json_option(parser, help_text="JSON output"):
        parser.add_argument("--json", action="store_true", help=help_text)

    def page_options(parser, max_bytes):
        parser.add_argument("--max-bytes", type=int, default=max_bytes,
                            help="canonical compact UTF-8 JSON byte budget")
        parser.add_argument("--cursor", help="opaque cursor from a prior page")

    p_lint = command(sub, "lint", "lint .mem files")
    p_lint.add_argument("--strict", action="store_true",
                        help="exit non-zero on warnings too")

    p_map = command(sub, "map", "compact per-module index of a workspace")
    p_audit = command(sub, "audit", "summarize lifecycle, evidence and dependency coverage")
    p_audit.add_argument("--scope", help="count declarations in one exact scope")

    p_catalog = command(sub, "catalog", "bounded module/type/subject/status navigation")
    p_catalog.add_argument("--module", help="restrict to one module")
    p_catalog.add_argument(
        "--type", action="append", dest="types",
        help="restrict to a memory type (repeatable)")
    p_catalog.add_argument("--subject", help="restrict to a subject symbol")
    p_catalog.add_argument("--scope", help="exact declaration scope")
    p_catalog.add_argument(
        "--status", action="append", dest="statuses",
        help="restrict to a lifecycle status (repeatable)")
    p_catalog.add_argument("--limit", type=int, default=CATALOG_DEFAULT_LIMIT)
    page_options(p_catalog, CATALOG_DEFAULT_MAX_BYTES)
    p_catalog.add_argument("--order", choices=["asc", "desc"], default="asc")
    p_catalog.add_argument(
        "--representation", choices=["structured", "text"],
        help="payload representation (default: structured with --json, else text)")
    json_option(p_catalog, 'JSON envelope output')

    p_query = command(sub, "query", "query memory into an evidence pack")
    p_query.add_argument("-q", "--query", required=True, help="query text")
    p_query.add_argument("--type", "--kind", action="append", dest="kinds",
                         help="restrict to memory type (repeatable; --kind is deprecated)")
    p_query.add_argument("--subject", help="restrict to a subject symbol")
    p_query.add_argument("--scope", help="exact scope for ordinary hits, retaining applicable constraints")
    p_query.add_argument("--limit", type=int, default=8)
    p_query.add_argument("--max-bytes", type=int)

    p_candidates = command(sub, "candidates", "suggest active memories for host review")
    p_candidates.add_argument("-q", "--query", required=True, help="task text")
    p_candidates.add_argument("--project", default="", help="optional project context for ranking")
    p_candidates.add_argument("--runtime-role", default="", help="only suggest records with this runtime role")
    p_candidates.add_argument("--candidate-id", action="append", dest="candidate_ids",
                              help="limit the index to these declaration IDs (repeatable)")
    p_candidates.add_argument("--limit", type=int, default=8, help="maximum candidates to return (default: 8)")
    p_candidates.add_argument("--ranking", choices=("anchored", "bm25"), default="anchored",
                              help="rank rare task anchors or all matching task terms (BM25)")
    json_option(p_candidates)

    p_trace = command(sub, "trace", "bounded deterministic relation graph traversal")
    p_trace.add_argument("id", help="anchor declaration id (type:name or name)")
    p_trace.add_argument(
        "--anchor", action="append", default=[],
        help="additional anchor declaration id (repeatable)")
    direction = p_trace.add_mutually_exclusive_group()
    for traversal in ("outgoing", "incoming", "both"):
        direction.add_argument(
            "--" + traversal, action="store_const", const=traversal, dest="direction")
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
    page_options(p_trace, TRACE_DEFAULT_MAX_BYTES)
    p_trace.add_argument(
        "--include-provisional", action="store_true",
        help="include candidate/provisional nodes without granting authority")
    json_option(p_trace, 'JSON envelope output')

    p_explain = command(sub, "explain", "show one declaration")
    p_explain.add_argument("id", help="declaration id (type:name or name)")
    p_explain.add_argument("--impact", action="store_true",
                           help="show current successors, conflicts and downstream dependencies")
    p_explain.add_argument("--max-bytes", type=int)

    p_types = command(sub, "types", "list loaded standard and domain memory types")

    edge_sub = subgroup(sub, "edge", "experimental first-class explicit Edge workflow", "edge_action")

    edge_list = command(edge_sub, "list", "list compiled explicit Edges", staged)
    edge_list.add_argument("--include-inactive", action="store_true")
    edge_list.add_argument("--relation")
    json_option(edge_list, None)

    edge_show = command(edge_sub, "show", "show one explicit Edge", staged)
    edge_show.add_argument("id", help="stable Edge id")
    json_option(edge_show, None)

    edge_propose = command(edge_sub, "propose", "queue one explicit Edge or lifecycle event source file", staged)
    edge_propose.add_argument("--source-file", required=True)
    edge_propose.add_argument("--reason", default="")

    edge_confirm = command(edge_sub, "confirm", "human-confirm one pending Edge proposal", staged)
    edge_confirm.add_argument("id", help="proposal id")
    edge_confirm.add_argument("--into")

    for action in ("dispute", "retract", "supersede"):
        edge_transition = command(edge_sub, action, f"queue an append-only Edge {action} event", staged)
        edge_transition.add_argument("id", help="stable Edge id")
        edge_transition.add_argument("--evidence-source", required=True)
        edge_transition.add_argument("--evidence-quote", required=True)
        edge_transition.add_argument("--reason", default="")
        edge_transition.add_argument("--event-id", default="")
        edge_transition.add_argument("--event-at", default="")
        if action == "supersede":
            edge_transition.add_argument("--replacement", required=True)

    p_check = command(sub, "check", "preflight a proposed action or draft against MUST rules")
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
    json_option(p_check)
    p_check.add_argument("--max-bytes", type=int)
    p_check.add_argument("--intent-catalog", metavar="FILE",
                         help="opt in to rule applicability using a host-authored JSON catalog")
    p_check.add_argument("--intent-context", metavar="FILE",
                         help="JSON task metadata (domain, action, object) for --intent-catalog")
    p_check.add_argument("--intent-decision", metavar="FILE",
                         help="replay a trusted host's recorded interpretation for this task and catalog")

    rsub = subgroup(sub, "review", "governed review queue and policy routing", "action")

    r_verify = command(rsub, "verify", "check proposal and audit consistency without writing", staged)
    r_verify.add_argument("--workers", type=int, default=1, help="parallel proposal readers (1-32)")
    r_list = command(rsub, "list", "list proposals", staged)
    r_list.add_argument("--status", default="pending",
                        choices=["pending", "approved", "rejected", "all"])

    r_show = command(rsub, "show", "show one proposal with its source", staged)
    r_show.add_argument("id", help="proposal id")
    r_show.add_argument("--into", help="target .mem file for the review fingerprint")

    r_approve = command(rsub, "approve", "approve a proposal and merge it into a .mem file", staged)
    r_approve.add_argument("id", help="proposal id")
    r_approve.add_argument("--into",
                           help="target .mem file (default: <workspace>/approved.mem)")
    r_approve.add_argument("--force", action="store_true",
                           help="merge even if re-validation reports errors")
    r_approve.add_argument("--expected-fingerprint",
                           help="require the review_fingerprint printed by review show")

    r_reject = command(rsub, "reject", "reject a proposal", staged)
    r_reject.add_argument("id", help="proposal id")
    r_reject.add_argument("--reason", default="", help="why it was rejected")

    policy_sub = subgroup(rsub, "policy", "initialize, inspect, and validate review policy", "policy_action")
    rp_init = command(policy_sub, "init", "write a safe disabled policy.json template", staged)
    rp_init.add_argument(
        "--force", action="store_true", help="replace an existing policy.json")
    rp_show = command(policy_sub, "show", "show the current review policy", staged)
    rp_validate = command(policy_sub, "validate", "validate policy, registry kinds, and target boundary", staged)

    r_digest = command(rsub, "digest", "review pending, sampled, auto-approved, and flagged writes", staged)
    r_digest.add_argument("--since", help="inclusive ISO-8601 audit timestamp")

    r_stats = command(rsub, "stats", "replay review routing and human-quality metrics", staged)

    r_audit = command(rsub, "audit", "record human confirm/flag for a policy auto-approval", staged)
    r_audit.add_argument("id", help="auto-approved proposal id")
    r_audit.add_argument(
        "--verdict", required=True, choices=["confirm", "flag"])
    r_audit.add_argument("--reason", default="", help="human review reason")

    esub = subgroup(sub, "eval", "run reproducible evaluation suites", "eval_kind")
    e_retrieval = command(esub, "retrieval", "check layered retrieval with a JSONL suite")
    e_retrieval.add_argument("--cases", required=True, help="JSONL retrieval case file")
    e_compliance = command(esub, "compliance", "run constraint-compliance benchmark cases")
    e_compliance.add_argument("--cases", required=True,
                              help="JSONL compliance case file")

    for reader in (p_lint, p_audit, p_map, p_query, p_explain, p_types, r_list, r_show, e_retrieval,
                   rp_show, r_digest, r_stats, r_audit, r_verify, e_compliance):
        json_option(reader)

    args = parser.parse_args(argv)
    if args.command in {"query", "explain", "check"}:
        args.explicit_budget = args.max_bytes is not None
        try:
            args.max_bytes = _validated_bytes(args.max_bytes if args.explicit_budget else DEFAULT_READ_MAX_BYTES)
        except ValueError as exc:
            return _failure(f"invalid {args.command} request: {exc}", 2)
    if args.command == "review":
        return _review(args)
    ws = _load(args.paths)

    if args.command == "audit":
        from memdsl.audit import audit_workspace
        try:
            report = audit_workspace(compile_workspace(ws, paths=args.paths), scope=args.scope)
        except ValueError as exc:
            return _request_error(args, "invalid", exc, str(exc), schema="memdsl.audit.v1", code=2)
        if args.json:
            print(_json_text(report))
        elif not report["ok"]:
            print(report["status"])
        else:
            print(f'{report["records"]} records, {report["distinct_scopes"]} current scopes')
            for field in ("lanes", "coverage", "links_from_active", "review"):
                print(field, " ".join(f"{name}={n}" for name, n in report[field].items()))
        return 0 if report["ok"] else 1

    if args.command == "lint":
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
                "diagnostics": [d.as_dict() for d in diags],
            }
            if ws.explicit_edges_enabled:
                payload["explicit_edges"] = len(ws.explicit_edges)
                payload["edge_events"] = len(ws.edge_events)
            print(_json_text(payload))
            return 1 if failed else 0
        for d in diags:
            print(d.render())
        counts = [f"{len(ws.declarations)} declarations"]
        if ws.explicit_edges_enabled:
            counts.extend((f"{len(ws.explicit_edges)} explicit Edge(s)", f"{len(ws.edge_events)} Edge event(s)"))
        counts.extend((f"{errors} error(s)", f"{warnings} warning(s)"))
        print("\n" + ", ".join(counts))
        return 1 if failed else 0

    if args.command == "map":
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
            print(_json_text(payload))
            return 2
        map_data = build_memory_map(compiled)
        if args.json:
            print(_json_text({"schema_version": "memdsl.map.v1", **map_data}))
        else:
            print(render_memory_map_text(map_data))
        return 0

    if args.command in {"catalog", "trace"}:
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        version = "v2" if view.enforcement_active else "v1"
        schema = f"memdsl.{args.command}.{version}"
        try:
            payload, representation = _navigation_page(
                args, view if view.enforcement_active else compiled)
        except (CatalogCursorError, TraceCursorError, TraceAnchorError) as exc:
            return _request_error(args, exc.code, exc, str(exc), schema=schema)
        except ValueError as exc:
            return _request_error(args, "invalid", exc, f"invalid {args.command} request: {exc}",
                                  error=f"invalid_{args.command}_request", schema=schema, code=2)
        if args.json or representation == "structured":
            print(_json_text(payload))
        elif args.command == "catalog":
            print(payload["rendered_text"])
        else:
            print(render_trace_text(payload))
        if args.command == "trace" and not payload.get("ok", True):
            return 1
        return 0

    if args.command == "candidates":
        from memdsl.candidates import CandidateIndex

        view = resolve_view(compile_workspace(ws, paths=args.paths))
        schema = "memdsl.candidates.v1"
        if view.blocked:
            return _request_error(args, "compiler_error", view.status, "workspace view is blocked", schema=schema, code=2)
        try:
            hits = CandidateIndex(view, candidate_ids=args.candidate_ids).suggest(args.query, view=view, project=args.project,
                                               limit=args.limit, ranking=args.ranking, runtime_role=args.runtime_role)
        except ValueError as exc:
            return _request_error(args, "invalid", exc, str(exc), schema=schema, code=2)
        if args.json:
            print(_json_text({"schema_version": schema, "view_id": view.view_id, "candidates": hits}))
        else:
            for hit in hits:
                print(f"{hit['score']:.3f}  {hit['id']}")
            if not hits:
                print("No matching candidates.")
        return 0

    if args.command == "query":
        if ws.enforcement_mode in {"quarantine", "strict"}:
            view = resolve_view(compile_workspace(ws, paths=args.paths))
            return _resolved("query", build_resolved_query, view, args.query,
                             **_options(args, "kinds", "subject", "scope", "limit", "max_bytes"))
        try:
            pack = build_evidence_pack(ws, args.query, **_options(args, "kinds", "subject", "scope", "limit"))
        except ValueError as exc:
            return _failure(f"invalid query request: {exc}", 2)
        return _legacy_output(args, pack.render_json() if args.json else pack.render_text())

    if args.command == "edge":
        compiled = compile_workspace(ws, paths=args.paths)
        if args.edge_action == "list":
            try:
                payload = build_explicit_edge_catalog(compiled, **_options(args, "include_inactive", "relation"))
            except ValueError as exc:
                return _failure(f"invalid edge request: {exc}", 2)
            if args.json:
                print(_json_text(payload))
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
                print(_json_text(payload))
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
            except (OSError, PolicyError, AuditLogError, SchemaError) as exc:
                return _failure(f"edge propose failed: {exc}")
            if not result.get("ok"):
                return _invalid_write("edge propose", result, "invalid")

            print(
                f"queued {result['proposal_id']}: {result['declaration_id']} "
                f"({result.get('reason_codes', ['human_review_required'])[0]})")
            return 0
        if args.edge_action == "confirm":
            try:
                result = confirm_edge_proposal(store, args.id, ws, _merge_target(args, "edges.mem"))
            except SchemaError as exc:
                return _failure(f"edge confirm failed: {exc}")
            if not result.get("ok"):
                return _failure(f"edge confirm failed: {result.get('status')}")
            print(
                f"confirmed {result['proposal_id']}: {result['declaration_id']} "
                f"-> {result['merged_into']}")
            return 0
        if args.edge_action in {"dispute", "retract", "supersede"}:
            try:
                result = propose_edge_transition(
                    store, args.paths, args.id, args.edge_action, client="memdsl-cli",
                    replacement=getattr(args, "replacement", ""),
                    **_options(args, "evidence_source", "evidence_quote", "reason", "event_id", "event_at"),
                )
            except SchemaError as exc:
                return _failure(f"edge {args.edge_action} failed: {exc}")
            if not result.get("ok"):
                return _invalid_write(f"edge {args.edge_action}", result, "invalid")
            print(
                f"queued {args.edge_action} {result['proposal_id']}: "
                f"{result['declaration_id']}")
            return 0

    if args.command == "explain":
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        if args.impact:
            from memdsl.audit import declaration_impact
            return _resolved("impact", declaration_impact, view, args.id, max_bytes=args.max_bytes)
        if view.enforcement_active:
            return _resolved("explain", build_resolved_explain, view, args.id, max_bytes=args.max_bytes)
        rendered = explain(compiled, args.id)
        return _legacy_output(args, _json_text(
            {"schema_version": "memdsl.explain.v1", "rendered_text": rendered}) if args.json else rendered)

    if args.command == "types":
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
            print(_json_text(payload))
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
        from memdsl.view import _validate_scope
        try:
            _validate_scope(args.scope)
        except ValueError as exc:
            return _failure(f"invalid check request: {exc}", 2)
        candidate_text = args.candidate
        if args.candidate_file:
            try:
                with open(args.candidate_file, "r", encoding="utf-8") as handle:
                    candidate_text = handle.read()
            except (OSError, UnicodeError) as exc:
                return _failure(f"cannot read candidate: {exc}", 2)
        if not str(args.task or "").strip() or not str(candidate_text or "").strip():
            return _failure("task and candidate must both be non-empty", 2)
        compiled = compile_workspace(ws, paths=args.paths)
        view = resolve_view(compiled)
        if args.intent_catalog or args.intent_context or args.intent_decision:
            return _check_with_intent(args, view, candidate_text)
        criteria = _options(args, "subject", "scope", "exceptions")
        if view.enforcement_active:
            return _resolved("check", build_resolved_check, view, args.task, candidate_text,
                             max_bytes=args.max_bytes, **criteria)
        pack = check_compliance(compiled, args.task, candidate_text, **criteria)
        return _legacy_output(args, pack.render_json() if args.json else pack.render_text(), pack.verdict)

    if args.command == "eval" and args.eval_kind == "retrieval":
        from memdsl.retrieval_eval import evaluate_retrieval
        try:
            report = evaluate_retrieval(ws, args.cases)
        except (OSError, ValueError) as exc:
            return _request_error(args, "invalid", exc, str(exc),
                                  schema="memdsl.retrieval_eval.v1", code=2)
        if args.json:
            print(_json_text(report))
        else:
            print(f'{report["passed"]}/{report["total"]} retrieval cases passed')
            for row in report["cases"]:
                if not row["passed"]:
                    print(_json_text(row))
        return 0 if report["ok"] else 1

    if args.command == "eval" and args.eval_kind == "compliance":
        try:
            cases = load_cases(args.cases)
        except (OSError, ValueError) as exc:
            return _failure(f"cannot load compliance cases: {exc}", 2)
        report = run_compliance_benchmark(ws, cases)
        print(_json_text(report)
              if args.json else render_benchmark_text(report))
        return 0 if report["status"] == "passed" else 1

    return 2


def _check_with_intent(args, view, candidate_text: str) -> int:
    from memdsl.applicability import TaskIntent, check_applicability, replay_intent

    try:
        if not args.intent_catalog:
            option = "--intent-decision" if args.intent_decision else "--intent-context"
            raise ValueError(f"{option} requires --intent-catalog")
        byte_limit = _validated_bytes(args.max_bytes)
        catalog = json.loads(Path(args.intent_catalog).read_text(encoding="utf-8"))
        context = (json.loads(Path(args.intent_context).read_text(encoding="utf-8"))
                   if args.intent_context else {})
        if not isinstance(context, dict) or set(context) - {"domain", "action", "object"}:
            raise ValueError("context must be an object with domain, action or object fields")
        if any(not isinstance(value, str) for value in context.values()):
            raise ValueError("context values must be strings")
        intent = TaskIntent(**context,
                            scopes=(args.scope,) if args.scope else (),
                            subjects=(args.subject,) if args.subject else ())
        if args.intent_decision:
            record = json.loads(Path(args.intent_decision).read_text(encoding="utf-8"))
            intent = replay_intent(view, args.task, catalog=catalog, observations=intent, record=record)
        result = check_applicability(view, args.task, candidate_text, intent=intent,
                                     catalog=catalog, exceptions=args.exceptions)
        if args.json:
            output = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        else:
            output = "\n".join([
                "VERDICT " + result["verdict"].upper(),
                "INTENT " + " ".join([result["intent_status"], *result["intent_ids"]]),
                "RULES " + " ".join(result["selected_ids"]),
            ])
        if len((output + "\n").replace("\n", os.linesep).encode("utf-8")) > byte_limit:
            raise ValueError("applicability result exceeds --max-bytes")
    except (OSError, ValueError) as exc:
        return _failure(f"invalid applicability request: {exc}", 2)
    print(output)
    return _VERDICT_EXIT[result["verdict"]]


def _navigation_page(args, source) -> tuple:
    if args.command == "catalog":
        representation = args.representation or (
            "structured" if args.json else "text")
        payload = build_memory_catalog(
            source, representation=representation,
            **_options(args, "module", "types", "subject", "scope", "statuses", "limit", "max_bytes", "cursor", "order"),
        )
        return payload, representation

    payload = trace_memory(
        source, [args.id] + list(args.anchor or []), max_depth=args.depth,
        **_options(args, "direction", "relations", "max_nodes", "max_edges", "max_bytes", "cursor", "include_provisional"),
    )
    return payload, None


def _review(args: argparse.Namespace) -> int:
    store = ReviewStore(staging_dir_for(args.paths, args.staging))

    if args.action == "verify":
        from dataclasses import asdict
        from memdsl.review_index import verify_review
        try:
            report = verify_review(store, workers=args.workers)
        except (ValueError, OSError) as exc:
            return _request_error(args, "review_invalid", type(exc).__name__,
                                  f"review verification failed: {exc}")
        if not report.proposals:
            return _request_error(args, "no_history", "no proposals",
                                  "no proposal history to verify")
        if args.json:
            print(_json_text(dict(schema_version="memdsl.review.verify.v1",
                                  ok=True, status="consistent", **asdict(report))))
        else:
            print("review membership and decisions consistent")
            for name, value in asdict(report).items():
                print(f"{name}  {value}")
        return 0

    if args.action == "policy":
        policy_path = os.path.join(store.staging_dir, POLICY_FILENAME)
        if args.policy_action == "init":
            if os.path.exists(policy_path) and not args.force:
                return _failure(f"policy already exists: {policy_path} (use --force to replace)")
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
                return _failure(f"no policy at {policy_path}; all proposals require human review",
                                1 if args.policy_action == "validate" else 0)
            target = store.validate_policy_target(policy, args.paths)
        except (PolicyError, OSError, ValueError) as exc:
            return _failure(f"policy invalid: {exc}")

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
            print(_json_text(payload) if args.json else _render_policy(payload))
            return 0
        print(f"policy valid: {policy_path}")
        print(f"source_hash: {policy.source_hash}")
        print(f"auto_merge_into: {target}")
        if disabled_reasons:
            print("automation disabled: " + ", ".join(disabled_reasons))
        return 0

    if args.action == "show":
        proposal = store.get(args.id)
        if proposal is None:
            return _request_error(args, "not_found", args.id, f"proposal '{args.id}' not found",
                                  error="proposal_not_found")
    if args.action in ("list", "show", "digest", "stats", "audit"):
        try:
            entries = store.audit_entries(strict=True)
            if args.action in ("list", "show"):
                metadata = proposal_review_metadata(entries)
        except AuditLogError as exc:
            return _request_error(args, "audit_invalid", exc, f"audit invalid: {exc}")

    if args.action in ("digest", "stats"):
        digest = args.action == "digest"
        view = None
        if digest and any(e["action"] == "post_review" and e["verdict"] == "flag" for e in entries):
            try:
                view = resolve_view(Workspace.load(args.paths))
            except (OSError, ParseError, ValueError) as exc:
                print(f"cannot verify revisions against the workspace: {exc}", file=sys.stderr)
        try:
            report = review_digest(entries, since=args.since, view=view) if digest else review_stats(entries)
        except (TypeError, ValueError) as exc:
            what = "build digest" if digest else "replay review stats"
            return _failure(f"cannot {what}: {exc}")
        render = _render_review_digest if digest else _render_review_stats
        print(_json_text(report) if args.json else render(report))
        if digest and args.since is None:
            try:
                store.record_audit("digest", **{key: report[key] for key in (
                    "cursor_source", "since", "through", "counts")})
            except (AuditLogError, ValueError) as exc:
                return _failure(f"cannot record digest cursor: {exc}")
        return 0

    if args.action == "audit":
        try:
            result = record_post_review(store, args.id, **_options(args, "verdict", "reason"))
        except (AuditLogError, TypeError, ValueError) as exc:
            return _request_error(args, "post_review_failed", exc, f"post-review failed: {exc}")
        if args.json:
            print(_json_text({
                "schema_version": "memdsl.review.audit.v1",
                **result,
            }))
            return 0 if result["ok"] else 1
        if not result["ok"]:
            return _failure(f"post-review failed: {result['status']}")
        print(
            f"recorded {result['verdict']} for {result['proposal_id']} "
            f"(assessment {result['assessment_hash']})"
        )
        if result.get("next_action"):
            print("next action: " + result["next_action"])
        return 0

    if args.action == "list":
        proposals = store.list(status=args.status)
        if args.json:
            print(_json_text({
                "schema_version": "memdsl.review.list.v1",
                "ok": True,
                "status": "ok",
                "filter": args.status,
                "proposals_dir": store.proposals_dir,
                "total": len(proposals),
                "proposals": [
                    _review_summary(p, metadata.get(p.id, {}))
                    for p in proposals
                ],
            }))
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
        p = proposal
        review = metadata.get(p.id, {})
        try:
            fingerprint = review_fingerprint(args.paths, p, _merge_target(args, "approved.mem"))
        except (OSError, ValueError) as exc:
            # Keep the original staged source inspectable when inputs are broken.
            fingerprint = None
            print(f"cannot fingerprint review: {exc}", file=sys.stderr)
        if args.json:
            print(_json_text({
                "schema_version": "memdsl.review.show.v1",
                "ok": True,
                "status": "ok",
                "proposal": _review_summary(p, review),
                "review_fingerprint": fingerprint,
                "source": p.source,
            }))
            return 0
        for key, value in p.summary().items():
            if value:
                print(f"{key}: {value}")
        for key in _REVIEW_FIELDS:
            if review.get(key):
                print(f"{key}: {review[key]}")
        if fingerprint:
            print(f"review_fingerprint: {fingerprint}")
        print("\n" + p.source.rstrip())
        return 0

    if args.action == "approve":
        proposal = store.get(args.id)
        if proposal is None:
            return _failure("approve failed: not_found")
        target = _merge_target(args, "approved.mem")
        try:
            # Take the default snapshot before loading: a concurrent approval
            # can finish between parsing the source and acquiring the lock.
            fingerprint = args.expected_fingerprint
            if fingerprint is None:
                fingerprint = review_fingerprint(args.paths, proposal, target)
            elif not fingerprint:
                return _failure("approve failed: empty review fingerprint")
            ws = _load(args.paths)
            result = store.approve(
                args.id, ws, target, force=args.force, workspace_paths=args.paths,
                expected_review_fingerprint=fingerprint,
            )
        except (OSError, ValueError) as exc:
            return _failure(f"approve failed: {exc}")
        if not result["ok"]:
            return _invalid_write("approve", result, result["status"], include_hint=True)
        print(f"approved {result['proposal_id']}: {result['declaration_id']} "
              f"-> {result['merged_into']}")
        for w in result.get("warnings", []):
            print(f"  warning[{w['code']}] {w['message']}")
        return 0

    if args.action == "reject":
        result = store.reject(args.id, reason=args.reason)
        if not result["ok"]:
            return _failure(f"reject failed: {result['status']}")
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
