"""A retrieval benchmark must catch regressions without copying source text."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.retrieval_eval import RETRIEVAL_EVAL_SCHEMA, evaluate_retrieval
from memdsl.view import resolve_view


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "retrieval"


def write_cases(path, *cases):
    target = path / "checks.jsonl"
    target.write_text("\n".join(json.dumps(row) for row in cases), encoding="utf-8")
    return target


def test_reproducible_example_shares_one_view_and_reports_counts_only():
    workspace = Workspace.load([str(FIXTURE)])
    cases = FIXTURE / "cases.jsonl"
    result = evaluate_retrieval(workspace, cases)
    assert result == evaluate_retrieval(resolve_view(workspace), cases)
    assert result["schema_version"] == RETRIEVAL_EVAL_SCHEMA
    assert result["ok"] and result["passed"] == result["total"] == 12
    assert not result["failed"]
    assert result["metrics"] == {
        "required_ids": 14, "matched_ids": 14, "forbidden_hits": 0, "status_mismatches": 0,
    }
    assert all(row["passed"] for row in result["cases"])
    rendered = json.dumps(result, ensure_ascii=False)
    assert not any(secret in rendered for secret in ("shipment", "货船", "fact:frames", "synthetic.mem"))


def test_detects_wrong_layer_forbidden_provisional_and_status_without_text(tmp_path):
    cases = write_cases(
        tmp_path,
        {"id": "wrong-layer", "query": "shipment", "scope": "gallery",
         "expect": {"should": ["fact:frames"], "forbid": ["boundary:wrapping"]}},
        {"id": "wrong-authority", "query": "夜航试点", "scope": "harbor",
         "expect": {"status": "ok", "forbid": ["fact:ferry_trial"]}},
        {"id": "expected-miss", "query": "paddleboat", "expect": {"status": "no_match"}},
    )
    result = evaluate_retrieval(Workspace.load([str(FIXTURE)]), cases)
    assert not result["ok"]
    assert (result["total"], result["passed"], result["failed"]) == (3, 1, 2)
    assert result["metrics"] == {
        "required_ids": 1, "matched_ids": 0, "forbidden_hits": 2, "status_mismatches": 1,
    }
    assert result["cases"][0]["missing"] == {"should": ["fact:frames"]}
    assert result["cases"][0]["forbidden_hits"] == ["boundary:wrapping"]
    assert result["cases"][1]["forbidden_hits"] == ["fact:ferry_trial"]
    rendered = json.dumps(result, ensure_ascii=False)
    assert not any(word in rendered for word in ("shipment", "夜航", "boundary:privacy", "Friday"))


def test_preserves_supplied_read_context_and_cannot_pass_a_blocked_view(tmp_path):
    workspace = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode="strict")
    source = '''
    fact restricted {
        claim: "cyan"
        access_policy { readers: [curator] }
        evidence { source: demo quote: "Synthetic." }
    }
    '''
    workspace.add_document(parse_text(source))
    cases = write_cases(tmp_path, {
        "id": "negative", "query": "cyan", "expect": {"forbid": ["fact:restricted"]}})
    view = resolve_view(workspace)
    assert evaluate_retrieval(view, cases)["ok"]
    trusted = resolve_view(view.compiled, replace(view.context, principal="curator", principal_trusted=True))
    assert not evaluate_retrieval(trusted, cases)["ok"]
    workspace.add_document(parse_text(source, file="other.mem"))
    blocked = evaluate_retrieval(workspace, cases)
    assert not blocked["ok"] and blocked["cases"][0]["status"] == "compiler_error"


@pytest.mark.parametrize("invalid", [
    {"id": ""}, {"query": "  "}, {"scop": "coast"}, {"scope": None}, {"scope": " coast"},
    {"types": "fact"}, {"types": []}, {"types": ["fact", "fact"]}, {"subject": 42},
    {"limit": True}, {"limit": -1}, {"limit": 1.1}, {"expect": {}},
    {"expect": {"status": "anything"}}, {"expect": {"forbid": "fact:x"}},
    {"expect": {"context": ["fact:x"], "forbid": ["fact:x"]}},
    {"expect": {"must": ["fact:x", "fact:x"]}}, {"expect": {"should": ["x"]}},
    {"expect": {"should": []}}, {"expect": {"unexpected": ["fact:x"]}},
])
def test_malformed_cases_fail_loud_without_echoing_input(tmp_path, invalid):
    case = {"id": "sample", "query": "placeholder", "expect": {"status": "ok"}, **invalid}
    with pytest.raises(ValueError, match="line 1") as error:
        evaluate_retrieval(Workspace(), write_cases(tmp_path, case))
    assert "placeholder" not in str(error.value)


def test_bad_files_fail_without_path_or_query_content(tmp_path):
    path = tmp_path / "unlisted.jsonl"
    with pytest.raises(ValueError, match="UTF-8"):
        evaluate_retrieval(Workspace(), path)
    for content, issue in [
        (b"\n", "no retrieval cases"),
        (b"\xff", "UTF-8"),
        (b'{"id":"hidden","id":"other"}', "duplicate JSON key"),
        (b'{"id":"hidden",', "invalid JSON"),
        (b"[]", "case object"),
    ]:
        path.write_bytes(content)
        with pytest.raises(ValueError, match=issue) as error:
            evaluate_retrieval(Workspace(), path)
        assert "unlisted" not in str(error.value) and "hidden" not in str(error.value)
    case = {"id": "duplicate", "query": "placeholder", "expect": {"status": "ok"}}
    with pytest.raises(ValueError, match="line 2: duplicate case id"):
        evaluate_retrieval(Workspace(), write_cases(tmp_path, case, case))
