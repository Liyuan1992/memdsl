"""Synthetic authority checks for malformed declaration envelopes."""

import json

import pytest

from memdsl.applicability import check_applicability
from memdsl.cli import main
from memdsl.compiler import compile_workspace
from memdsl.compliance import check_compliance, execute_confirmed_constraints
from memdsl.linter import lint
from memdsl.mcp_service import MemdslMCPService
from memdsl.model import Workspace
from memdsl.parser import ParseError, parse_text
from memdsl.query import build_evidence_pack
from memdsl.schema import SchemaError, TypeDescriptor
from memdsl.serving import build_resolved_check, build_resolved_query
from memdsl.view import resolve_view


PROOF = 'evidence { source: fiction quote: "Synthetic entry." }'
BASE = f'fact base {{ claim: "Beacon base." {PROOF} }}'


def rule(fields, proof=PROOF):
    return f'''boundary gate {{
        scope: global rule: "Beacon." guard {{ deny_any: [red] }}
        exceptions: [waiver] {proof} {fields}
    }}'''


def workspace(source, mode="strict"):
    ws = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    ws.add_document(parse_text(source, file="fictional.mem"))
    return ws


@pytest.mark.parametrize("mode", ["report", "quarantine", "strict"])
@pytest.mark.parametrize("fields,code", [
    ("lifecycle: candidate", "invalid_lifecycle"),
    ("lifecycle: [candidate]", "invalid_lifecycle"),
    ("lifecycle.status: candidate", "invalid_lifecycle"),
    ("lifecycle { stats: candidate }", "unknown_lifecycle_field"),
    ("lifecycle { status: active valid_untill: 2001-01-01 }", "unknown_lifecycle_field"),
    ("status: actve", "invalid_lifecycle_status"),
    ('status: ""', "invalid_lifecycle_status"),
    ("lifecycle { status: [active] }", "invalid_lifecycle_status"),
    ("status: retracted lifecycle { status: active }", "conflicting_lifecycle_field"),
    ("status: active lifecycle { status: candidate }", "conflicting_lifecycle_field"),
    ("valid_until: 2025-02-29", "invalid_lifecycle_date"),
    ("lifecycle { as_of: 20260101 }", "invalid_lifecycle_date"),
    ("valid_until: 2001-01-01 lifecycle { valid_until: 2081-01-01 }", "conflicting_lifecycle_field"),
    ("as_of: 2002-01-01 valid_until: 2001-01-01", "invalid_lifecycle_date"),
    ('evidence: "synthetic"', "invalid_evidence"),
    ('evidence.source: fiction evidence.quote: "Synthetic."', "invalid_evidence"),
    ("evidence: [synthetic]", "invalid_evidence"),
    ("evidence {}", "invalid_evidence"),
    ('evidence { source: " " quote: "Synthetic." }', "invalid_evidence"),
    ('evidence { source: fiction quote: [synthetic] }', "invalid_evidence"),
])
def test_malformed_authority_cannot_execute_or_supersede(mode, fields, code):
    proof = "" if fields.startswith("evidence") else PROOF
    ws = workspace(BASE + "\n" + rule(fields + " supersedes: base", proof), mode)
    compiled = compile_workspace(ws)
    item = compiled.resolved_by_id["boundary:gate"]
    assert code in {d.code for d in lint(compiled) if d.severity == "error"}
    assert item.status == item.lifecycle["status"] == "invalid"
    assert not compiled.authoritative_supersedes
    view = resolve_view(compiled)
    assert code in {d.code for d in view.diagnostics}
    assert [d.id for d in view.authoritative] == ["fact:base"]
    assert view.lane_for(item) == ("excluded" if mode == "report" else "quarantined")
    assert not build_evidence_pack(compiled, "beacon").must
    assert not build_resolved_query(view, "beacon")["evidence_pack"]["must"]
    check = build_resolved_check(view, "beacon", "red")
    assert check["status"] == ("needs_review" if mode == "report" else "quarantined")
    legacy = check_compliance(compiled, "beacon", "red")
    assert legacy.verdict == "needs_review" and not legacy.evaluated
    assert execute_confirmed_constraints(view, "beacon", "red", constraint_ids=[]).verdict == "needs_review"


@pytest.mark.parametrize("fields", [
    "",
    "lifecycle {}",
    'lifecycle { note: "Fictional." }',
    "status: active lifecycle { status: active }",
    'as_of: 2028-02-29 lifecycle { as_of: " 2028-02-29 " }',
])
def test_omission_and_equivalent_spelling_preserve_authority(fields):
    ws = workspace(rule(fields))
    assert lint(ws) == []
    assert [item.id for item in resolve_view(ws).authoritative] == ["boundary:gate"]


@pytest.mark.parametrize("fields", ["status: candidate", "lifecycle { status: candidate }"])
def test_candidate_may_omit_evidence_but_not_forge_it(fields):
    ws = workspace(rule(fields, ""))
    assert lint(ws) == []
    assert [d.id for d in resolve_view(ws).provisional] == ["boundary:gate"]
    for malformed in ('evidence: "synthetic"', "valid_until: 2025-02-29"):
        damaged = workspace(rule(fields, malformed))
        assert any(d.severity == "error" for d in lint(damaged))
        assert build_resolved_check(resolve_view(damaged), "beacon", "red")["status"] == "allow"


@pytest.mark.parametrize("fields", [
    'status: retracted status: "active"',
    'lifecycle { status: "candidate" status: active }',
    "lifecycle: candidate lifecycle { status: active }",
    'evidence { source: fake quote: "first" quote: "second" }',
    "valid_until: 2001-01-01 valid_until: 2081-01-01",
])
def test_repeated_authority_field_cannot_overwrite_source(fields):
    with pytest.raises(ParseError, match="conflicting"):
        parse_text("fact sample { " + fields + " }")
    raw = parse_text('fact sample { status: active status: "active" x: first x: next }')
    assert raw.declarations[0].fields == {"status": "active", "x": "next"}


def test_schema_defaults_cannot_hide_invalid_status_or_override_explicit_source():
    with pytest.raises(SchemaError, match="status"):
        TypeDescriptor("fiction.case", "assertion", defaults={"status": "actve"})
    ws = workspace("")
    ws.registry.register(TypeDescriptor(
        "fiction.case", "assertion", defaults={"lifecycle": {"status": "candidate"}}))
    ws.add_document(parse_text("fiction.case a {} fiction.case b { status: active }"))
    assert [d.status for d in ws.declarations] == ["candidate", "active"]
    assert lint(ws) == []
    ws.registry.register(TypeDescriptor(
        "fiction.season", "assertion", defaults={"valid_until": "2030-04-01"}))
    ws.add_document(parse_text("fiction.season c { lifecycle { as_of: 2030-04-02 } }"))
    assert ws.declarations[-1].status == "invalid"
    assert [d.code for d in lint(ws)] == ["invalid_lifecycle_date"]


@pytest.mark.parametrize("event", [False, True])
def test_explicit_edge_or_event_cannot_override_an_inactive_status(event):
    ws = Workspace(schema_version="memdsl.workspace.v3", explicit_edges_enabled=True)
    conflict = "status: candidate lifecycle { status: active }"
    fields = "lifecycle { status: candidate }" if event else conflict
    source = f'''entity Recorder {{}} {BASE}
        fact second {{ claim: "Fictional." {PROOF} }}
        relation_edge link {{
          declared_by: "entity:Recorder" source: "fact:base" target: "fact:second"
          relation: supports {fields} {PROOF}
        }}'''
    if event:
        source += f'''relation_edge_event accept {{
          edge: "relation_edge:link" action: confirm event_at: "2026-01-01T00:00:00Z"
          {conflict} {PROOF}
        }}'''
    ws.add_document(parse_text(source))
    compiled = compile_workspace(ws)
    assert not compiled.authoritative_explicit_edges
    code = "invalid_edge_event_lifecycle" if event else "invalid_edge_lifecycle"
    assert code in {d.code for d in lint(compiled)}


def test_mutating_a_parsed_envelope_cannot_reuse_an_active_decision():
    ws = workspace(rule("lifecycle { status: active }"))
    item = ws.declarations[0]
    assert item.status == "active"
    item.fields["evidence"]["source"] = ""
    assert item.status == "invalid"
    item.fields["evidence"]["source"] = "fiction"
    assert item.status == "active"
    item.fields["lifecycle"]["stats"] = "candidate"
    assert item.status == "invalid"


@pytest.mark.parametrize("mode", ["report", "quarantine", "strict"])
def test_cli_mcp_and_intent_agree_on_unavailable_rule(tmp_path, capsys, mode):
    (tmp_path / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [], "linking": {"visibility": "report"},
        "enforcement": {"mode": mode},
    }), encoding="utf-8")
    source = rule("lifecycle { stats: candidate }")
    (tmp_path / "fictional.mem").write_text(source, encoding="utf-8")
    service = MemdslMCPService([str(tmp_path)])
    assert service.status()["active_declarations"] == 0
    assert service.query("beacon")["evidence_pack"]["must"] == []
    assert service.check("beacon", "red")["status"] == ("needs_review" if mode == "report" else "quarantined")
    assert service.propose('fact next { claim: "Fiction." evidence: fake }')["status"] == "invalid"
    assert main(["lint", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["diagnostics"][0]["code"] == "unknown_lifecycle_field"
    main(["query", str(tmp_path), "-q", "beacon", "--json"])
    query = json.loads(capsys.readouterr().out)
    assert query.get("evidence_pack", query)["must"] == []
    assert main(["check", str(tmp_path), "-t", "beacon", "-c", "red", "--json"]) != 0
    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "needs_review"
    catalog = {"schema_version": "memdsl.intent_catalog.example.v1", "intents": [{
        "id": "seal", "domain": "archive", "action": "seal", "object": "card", "rule_ids": [],
    }]}
    assert check_applicability(workspace(source, mode), "seal card", "red", catalog=catalog)["verdict"] == "needs_review"
