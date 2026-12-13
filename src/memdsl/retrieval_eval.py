"""Offline, read-only retrieval checks over one resolved workspace view.

Only case identifiers, counts, statuses and expected ids appear in a report.
In particular an unexpected match cannot disclose unlisted declarations.
"""

from __future__ import annotations

import json
import re

from memdsl.query import build_resolved_evidence_pack
from memdsl.view import ResolvedView, _validate_scope, resolve_view


RETRIEVAL_EVAL_SCHEMA = "memdsl.retrieval_eval.v1"
_LAYERS = ("must", "should", "context", "provisional")
_OPTIONS = ("types", "subject", "scope", "limit")
_STATUSES = ("ok", "no_match", "provisional_only", "quarantined")


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _name(value):
    return isinstance(value, str) and bool(value) and value.strip() == value


def _names(values):
    return (isinstance(values, list) and bool(values) and all(map(_name, values))
            and len(set(values)) == len(values))


def _validate_case(case):
    if not isinstance(case, dict) or set(case) - {"id", "query", "expect", *_OPTIONS}:
        raise ValueError("expected a case object with only supported fields")
    if not _name(case.get("id")):
        raise ValueError("expected a non-empty case id")
    if not isinstance(case.get("query"), str) or not case["query"].strip():
        raise ValueError("expected a non-empty query")
    if "scope" in case and _validate_scope(case["scope"]) is None:
        raise ValueError("omit scope instead of passing null")
    if "subject" in case and not _name(case["subject"]):
        raise ValueError("subject must be a non-empty string")
    if "types" in case and not _names(case["types"]):
        raise ValueError("types must be a non-empty list of unique strings")
    if "limit" in case and (type(case["limit"]) is not int or case["limit"] < 0):
        raise ValueError("limit must be a nonnegative integer")

    expect = case.get("expect")
    if not isinstance(expect, dict) or not expect or set(expect) - {*_LAYERS, "forbid", "status"}:
        raise ValueError("expect needs at least one supported assertion")
    if "status" in expect and expect["status"] not in _STATUSES:
        raise ValueError("unsupported expected status")
    seen = set()
    for key in (*_LAYERS, "forbid"):
        if key not in expect:
            continue
        items = expect[key]
        if not _names(items) or not all(re.fullmatch(r"[^:\s]+:[^:\s]+", item) for item in items):
            raise ValueError(f"expect.{key} must be a non-empty list of unique type:name ids")
        if seen.intersection(items):
            raise ValueError("incompatible expectations for the same id")
        seen.update(items)


def _read_cases(path):
    cases = []
    ids = set()
    try:
        with open(path, encoding="utf-8-sig") as source:
            for number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    case = json.loads(line, object_pairs_hook=_unique_keys)
                    _validate_case(case)
                    if case["id"] in ids:
                        raise ValueError("duplicate case id")
                except json.JSONDecodeError:
                    raise ValueError(f"line {number}: invalid JSON") from None
                except ValueError as exc:
                    raise ValueError(f"line {number}: {exc}") from None
                ids.add(case["id"])
                cases.append(case)
    except (OSError, UnicodeError):
        raise ValueError("cannot read UTF-8 retrieval cases") from None
    if not cases:
        raise ValueError("no retrieval cases found")
    return cases


def evaluate_retrieval(workspace, cases_path) -> dict:
    """Check required per-layer ids, forbidden ids across layers and status.

    The JSONL file is fully validated before the first query. Resolve once
    so every case sees the same authority, permissions and effective date.
    A caller with a trusted principal should supply its existing ResolvedView.
    """
    cases = _read_cases(cases_path)
    view = workspace if isinstance(workspace, ResolvedView) else resolve_view(workspace)
    metrics = {"required_ids": 0, "matched_ids": 0, "forbidden_hits": 0, "status_mismatches": 0}
    rows = []
    for case in cases:
        options = {k: case[k] for k in _OPTIONS if k in case}
        pack = build_resolved_evidence_pack(view, case["query"], **options)
        found = {
            "must": {d.id for d in pack.must},
            "should": {d.id for d in pack.should},
            "context": {s.declaration.id for s in pack.context},
            "provisional": {s.declaration.id for s in pack.provisional},
        }
        expect = case["expect"]
        missing = {}
        for layer in _LAYERS:
            required = set(expect.get(layer, ()))
            metrics["required_ids"] += len(required)
            metrics["matched_ids"] += len(required & found[layer])
            if required - found[layer]:
                missing[layer] = sorted(required - found[layer])
        forbidden = sorted(set(expect.get("forbid", ())) & set.union(*found.values()))
        metrics["forbidden_hits"] += len(forbidden)
        status_ok = pack.status != "compiler_error" and pack.status == expect.get("status", pack.status)
        metrics["status_mismatches"] += int(not status_ok)
        rows.append({
            "id": case["id"],
            "passed": status_ok and not missing and not forbidden,
            "status": pack.status,
            "missing": missing,
            "forbidden_hits": forbidden,
        })

    total = len(rows)
    passed = sum(row["passed"] for row in rows)
    return {
        "schema_version": RETRIEVAL_EVAL_SCHEMA,
        "ok": passed == total,
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "metrics": metrics,
        "cases": rows,
    }
