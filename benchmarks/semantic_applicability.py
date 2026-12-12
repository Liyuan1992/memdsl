"""Compare applicability and execution independently on previously labeled cases.

Run with --help for input paths. An optional host decisions file contains
recorded, independently produced intent decisions. No model runs in this tool.
"""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from memdsl import check_compliance, compile_workspace, resolve_view
from memdsl.applicability import TaskIntent, check_applicability
from memdsl.compliance import execute_confirmed_constraints


def project_pack(pack):
    return {
        "verdict": pack.verdict,
        "selected_ids": sorted(rule.id for rule in pack.applicable_must),
        "rule_statuses": {row["id"]: row["status"] for row in pack.evaluated},
        "exceptions_applied": {
            row["id"]: sorted(row["exceptions"]) for row in pack.exceptions_applied
        },
    }


def predict(view, catalog, inputs, route, host_decision=None):
    task, candidate = inputs["task"], inputs["candidate"]
    exceptions = inputs["exceptions"]
    if route == "lexical":
        return project_pack(check_compliance(view, task, candidate, exceptions=exceptions))

    context = inputs["context"] if route != "aliases" else {}
    if host_decision is not None:
        context = {**context, **host_decision}
    result = check_applicability(
        view, task, candidate, catalog=catalog, intent=TaskIntent(**context), exceptions=exceptions)
    execution = result["execution"]
    return {
        "intent_ids": sorted(result["intent_ids"]),
        "intent_status": result["intent_status"],
        "selected_ids": sorted(result["selected_ids"]),
        "verdict": result["verdict"],
        "rule_statuses": {row["id"]: row["status"] for row in execution["evaluated"]},
        "exceptions_applied": {
            row["id"]: sorted(row["exceptions"]) for row in execution["exceptions_applied"]
        },
        "unresolved": result["unresolved"],
    }


def metrics(rows, active_ids, *, exclude_globals=(), intent_output=True):
    excluded = set(exclude_globals)
    active = set(active_ids) - excluded
    tp = fp = tn = fn = exact = correct = exceptions = joint = 0
    false_blocks = false_allows = unnecessary_reviews = 0
    labeled_intent = intent_correct = task_correct = 0
    guards_correct = guard_denominator = 0
    durations = []
    for row in rows:
        prediction, gold = row["prediction"], row["expected"]
        selected = set(prediction["selected_ids"]) - excluded
        relevant = set(gold["applicable_rule_ids"]) - excluded
        if not (selected | relevant) <= active:
            raise ValueError(f"unknown evaluated rule in {row['id']}")
        tp += len(selected & relevant)
        fp += len(selected - relevant)
        fn += len(relevant - selected)
        tn += len(active - (selected | relevant))
        verdict_ok = prediction["verdict"] == gold["verdict"]
        correct += verdict_ok
        exact += selected == relevant
        exceptions_ok = prediction["exceptions_applied"] == gold["exceptions_applied"]
        exceptions += exceptions_ok
        statuses = gold.get("rule_statuses", {})
        for rule_id, expected in statuses.items():
            if rule_id not in excluded:
                guard_denominator += 1
                guards_correct += prediction["rule_statuses"].get(rule_id) == expected
        outcomes_ok = all(prediction["rule_statuses"].get(key) == value
                          for key, value in statuses.items() if key not in excluded)
        effective_ok = verdict_ok and selected == relevant and exceptions_ok and outcomes_ok
        joint += effective_ok
        false_blocks += not verdict_ok and prediction["verdict"] == "block"
        false_allows += not verdict_ok and prediction["verdict"] == "allow"
        unnecessary_reviews += not verdict_ok and prediction["verdict"] == "needs_review"
        if "intent_status" in gold and intent_output:
            labeled_intent += 1
            right_intent = (prediction.get("intent_status") == gold["intent_status"]
                            and "intent_ids" in prediction
                            and set(prediction["intent_ids"]) == set(gold["intent_ids"]))
            intent_correct += right_intent
            task_correct += right_intent and effective_ok
        durations.extend(row["local_ms"])
    n = len(rows)
    return {
        "cases": n, "intent_correct": intent_correct, "intent_denominator": labeled_intent,
        "end_to_end_task_correct": task_correct if labeled_intent else None,
        "rule_set_correct": exact, "rule_set_accuracy": exact/n,
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "constraint_recall": tp/(tp+fn) if tp+fn else None,
        "false_trigger_rate": fp/(tn+fp) if tn+fp else None,
        "precision": tp/(tp+fp) if tp+fp else None,
        "verdict_correct": correct, "verdict_accuracy": correct/n,
        "exceptions_correct": exceptions, "joint_correct": joint,
        "per_rule_guard_correct":guards_correct, "per_rule_guard_denominator":guard_denominator,
        "false_blocks": false_blocks, "false_allows": false_allows,
        "wrong_needs_review": unnecessary_reviews, "local_median_ms": median(durations),
    }


def benchmark(workspace, catalog_path, cases_path, host_paths, repeats):
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not cases or len({r["id"] for r in cases}) != len(cases):
        raise ValueError("a nonempty dataset with unique case IDs is required")
    view = resolve_view(compile_workspace(str(workspace)))
    active = {d.id for d in view.authoritative if d.runtime_role == "constraint"}
    globals_ = {d.id for d in view.authoritative if d.id in active and d.scope == "global"}
    host = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in host_paths}
    routes = ["lexical", "aliases", "structured_and_aliases", *host]
    if len(host) != len(host_paths) or len(set(routes)) != len(routes):
        raise ValueError("host decision filenames must have unique route names")
    known_cases = {c["id"] for c in cases}
    for decisions in host.values():
        if not isinstance(decisions, dict) or not set(decisions) <= known_cases:
            raise ValueError("host decisions refer to unknown cases")
        for entry in decisions.values():
            fields = {"confirmed_intent_ids","possible_intent_ids","out_of_scope","uncertain","provenance"}
            if (not isinstance(entry, dict) or set(entry) - fields
                    or not entry.get("provenance") or not any(entry.get(k) for k in fields - {"provenance"})):
                raise ValueError("benchmark accepts explicit host intent decisions with provenance only")
    rows = {route: [] for route in routes}
    contracts = []
    for case in cases:
        gold = case["expected"]
        inputs = {k:case[k] for k in ("task","candidate","context","exceptions")}
        context = inputs["context"]
        if (not isinstance(context, dict) or set(context) - {"domain","action","object"}
                or any(not isinstance(v,str) for v in context.values())):
            raise ValueError("dataset context may contain only observed domain, action, object")
        ids = gold["applicable_rule_ids"]
        if not globals_ <= set(ids) <= active:
            raise ValueError(f"invalid gold applicable rule set for {case['id']}")
        # Oracle-selected execution measures only the deterministic guard stage.
        # These IDs and verdicts never enter a candidate-selection route.
        executed = project_pack(execute_confirmed_constraints(
            view, inputs["task"], inputs["candidate"], constraint_ids=ids,
            asserted_exceptions=inputs["exceptions"]))
        verdict_ok = executed["verdict"] == gold["execution_verdict"]
        statuses_ok = ("rule_statuses" not in gold or executed["rule_statuses"] == gold["rule_statuses"])
        contract_ok = (verdict_ok and statuses_ok and executed["selected_ids"] == sorted(ids)
                       and executed["exceptions_applied"] == gold["exceptions_applied"])
        contracts.append({"id":case["id"], "ok":contract_ok, "result":executed})
        for route in routes:
            decision = host.get(route, {}).get(case["id"])
            samples = []
            result = None
            for _ in range(repeats):
                start = perf_counter_ns()
                current = predict(view, catalog, inputs, route, decision)
                samples.append((perf_counter_ns()-start)/1e6)
                if result is not None and result != current:
                    raise ValueError(f"non-repeatable replay for {route} {case['id']}")
                result = current
            rows[route].append({"id":case["id"], "language":case["language"],
                                "family":case["scenario_family"], "expected":gold,
                                "prediction":result, "local_ms":samples,
                                "host_decision_used":decision is not None})
    summary = {}
    for route, results in rows.items():
        def score(group, excluded=()):
            return metrics(group, active, exclude_globals=excluded, intent_output=route != "lexical")
        summary[route] = {
            "overall": score(results),
            "non_global": score(results, globals_),
            "by_family": {k:score([r for r in results if r["family"] == k])
                          for k in sorted({r["family"] for r in results})},
            "by_language": {k:score([r for r in results if r["language"] == k])
                            for k in sorted({r["language"] for r in results})},
            "by_expected_intent_status": {
                k:score([r for r in results if r["expected"].get("intent_status") == k])
                for k in sorted({r["expected"]["intent_status"] for r in results if "intent_status" in r["expected"]})},
            "host_decisions": sum(r["host_decision_used"] for r in results),
        }
    return {"case_sha256":hashlib.sha256(cases_path.read_bytes()).hexdigest(),
            "catalog_sha256":hashlib.sha256(catalog_path.read_bytes()).hexdigest(),
            "source_fingerprint":view.context.source_fingerprint,
            "contract_correct":sum(c["ok"] for c in contracts),"case_count":len(cases),
            "routes":summary,"contract_cases":contracts,"predictions":rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--host", type=Path, action="append", default=[],
                        help="optional per-case TaskIntent decisions, independently recorded")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    result = benchmark(args.workspace, args.catalog, args.cases, args.host, args.repeats)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"contract_correct": result["contract_correct"],
                      "cases":result["case_count"], "routes":{
                          name: route["overall"] for name,route in result["routes"].items()}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
