"""Synthetic MCP checks for one-sided relationships and bounded authority."""

import json

import pytest

from memdsl._wire import json_size
from memdsl.mcp_service import MemdslMCPService


def service(path, source, mode="report", *, trusted=False):
    if mode != "report":
        (path / "memdsl.json").write_text(json.dumps({
            "schema_version": "memdsl.workspace.v2", "schemas": [],
            "linking": {"visibility": "report"}, "enforcement": {"mode": mode},
        }), encoding="utf-8")
    (path / "garden.mem").write_text(source, encoding="utf-8")
    return MemdslMCPService([str(path)], scopes="read:summary,read:search",
                             principal="keeper", principal_trusted=trusted)


def fact(key, claim, fields="", quote="Synthetic note"):
    return (f'fact {key} {{ claim: "{claim}" {fields} '
            f'evidence {{ source: fiction quote: "{quote}" }} }}\n')


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_one_sided_conflict_surfaces_in_both_directions_without_changing_hits(tmp_path, mode):
    svc = service(tmp_path, fact("early", "violet", "conflicts_with: [late, late]")
                  + fact("late", "daisy"), mode)
    for query, key, other in [("violet", "early", "late"), ("daisy", "late", "early"),
                              ("violet daisy", "early", "late")]:
        result = svc.query(query, limit=1)
        pack = result["evidence_pack"]
        assert [d["id"] for d in pack["context"]] == ["fact:" + key]
        assert not pack["conflicts"]
        assert pack["review_hints"] == [
            {"code": "conflict_outside_selection", "id": "fact:" + key,
             "related_ids": ["fact:" + other]}]
        assert "review_hints" in " ".join(result["next_actions"])
        if mode == "report":
            assert "REVIEW BEFORE USE" in result["rendered_text"]
    together = svc.query("violet daisy")["evidence_pack"]
    assert [d["conflicts_with"] for d in together["conflicts"]] == ["late", "late"]
    assert "review_hints" not in together


@pytest.mark.parametrize("mode", ["report", "strict"])
@pytest.mark.parametrize("fields", [
    'access_policy { readers: [keeper] }', "status: candidate", "status: retracted",
])
def test_conflict_hints_require_current_readable_endpoints(tmp_path, fields, mode):
    source = (fact("early", "violet", "conflicts_with: late")
              + fact("late", "daisy", fields + " conflicts_with: early"))
    result = service(tmp_path, source, mode).query("violet")
    assert "review_hints" not in result["evidence_pack"]
    assert "fact:late" not in json.dumps(result)
    if mode == "strict" and "access_policy" in fields:
        allowed = service(tmp_path, source, mode, trusted=True).query("violet")
        assert allowed["evidence_pack"]["review_hints"][0]["related_ids"] == ["fact:late"]


def test_report_fork_follows_visible_paths_and_stops_after_join(tmp_path):
    base = (fact("base", "original") + fact("west", "violet", "supersedes: base")
            + fact("east", "rose", "supersedes: base")
            + fact("east2", "daisy", "supersedes: east"))
    svc = service(tmp_path, base)
    for query in ("daisy", "violet", "daisy violet"):
        pack = svc.query(query, limit=1)["evidence_pack"]
        assert not pack["conflicts"]
        assert pack["review_hints"] == [
            {"code": "supersedes_fork", "id": "fact:base",
             "related_ids": ["fact:east2", "fact:west"]}]
    joined = service(tmp_path, base + fact("join", "agreed", "supersedes: [east2, west]"))
    assert "review_hints" not in joined.query("agreed")["evidence_pack"]
    private = base.replace('claim: "rose"', 'claim: "rose" access_policy { readers: [keeper] }')
    assert "review_hints" not in service(tmp_path, private).query("violet")["evidence_pack"]


@pytest.mark.parametrize("fields,expected", [
    ("status: retracted", True), ("valid_until: 2000-01-01", True),
    ("supports: missing", True), ("status: active", False), ("status: candidate", False),
    ("status: retracted access_policy { readers: [keeper] }", False),
])
def test_dependency_warning_does_not_promote_or_remove_memory(tmp_path, fields, expected):
    svc = service(tmp_path, fact("base", "rose", fields)
                  + fact("derived", "violet", "depends_on: base"), "strict")
    pack = svc.query("violet")["evidence_pack"]
    assert [d["id"] for d in pack["context"]] == ["fact:derived"]
    if expected:
        assert pack["review_hints"] == [
            {"code": "inactive_dependency", "id": "fact:derived", "related_ids": ["fact:base"]}]
    else:
        assert "review_hints" not in pack


RULE = '''boundary care {
  rule: "Keep cuttings indoors"
  scope: nursery
  force: hard
  exceptions: [inspection]
  guard { deny_any: [outdoors] }
  evidence { source: fiction quote: "Keep cuttings indoors" }
}
'''


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_empty_check_warns_about_coverage_without_changing_verdict(tmp_path, mode):
    svc = service(tmp_path, RULE, mode)
    result = svc.check("plan", "visit")
    assert result["status"] == result["compliance_pack"]["verdict"] == "allow"
    assert result["compliance_pack"]["evaluated"] == []
    assert result["coverage"] == "no_constraints_evaluated"
    assert "does not authorize" in result["boundary"]
    assert "scope" in result["next_actions"][0]
    assert "passed" not in str(result)
    checked = svc.check("plan", "visit", scope="nursery")
    assert checked["status"] == "allow" and checked["compliance_pack"]["evaluated"]
    assert "coverage" not in checked
    assert svc.check("plan", "outdoors", scope="nursery")["status"] == "block"


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_query_byte_limit_exact_fit_and_multibyte_evidence(tmp_path, mode):
    source = fact("early", "violet", "conflicts_with: late", quote="紫罗兰" * 900)
    svc = service(tmp_path, source + fact("late", "daisy"), mode)
    full = svc.query("violet")
    exact = json_size(full)
    assert svc.query("violet", max_bytes=exact) == full
    for budget in (exact - 1, 4300):
        partial = svc.query("violet", max_bytes=budget)
        assert json_size(partial) <= budget
        assert partial["truncated"] and partial["completeness"] == "partial"
        pack = partial["evidence_pack"]
        assert pack["review_hints"] == full["evidence_pack"]["review_hints"]
        assert pack["search_trace"]["truncated"]
        assert "evidence" not in pack["context"][0]
    assert svc.query("violet") == full
    assert svc.query("violet", max_bytes=1023)["status"] == "invalid"


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_budget_keeps_must_and_both_conflict_endpoints_or_fails_loud(tmp_path, mode):
    source = (RULE.replace("nursery", "global") + fact("a", "violet", "conflicts_with: z")
              + fact("b", "violet " + "草" * 1800) + fact("z", "violet"))
    svc = service(tmp_path, source, mode)
    result = svc.query("violet", max_bytes=4400)
    assert json_size(result) <= 4400 and result["completeness"] == "partial"
    pack = result["evidence_pack"]
    assert [d["id"] for d in pack["context"]] == ["fact:a", "fact:z"]
    assert pack["conflicts"][0]["conflicts_with"] == "z"
    assert pack["must"][0]["id"] == "boundary:care"
    if mode == "report":
        assert "rendered_text" not in result
        assert pack["must"][0]["exceptions"] == ["inspection"]
    tiny = svc.query("violet", max_bytes=1024)
    assert json_size(tiny) <= 1024 and tiny["status"] == "budget_limited"
    assert tiny["truncated"] and not tiny["ok"]
    assert "evidence_pack" not in tiny


def test_budget_limited_response_omits_unbounded_quarantine_metadata(tmp_path):
    source = "".join(fact("broken%d" % i, "violet", "supports: absent") for i in range(20))
    result = service(tmp_path, source, "strict").query("violet", max_bytes=1024)
    assert result["status"] == "budget_limited"
    assert json_size(result) <= 1024
