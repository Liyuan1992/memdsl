"""Synthetic scope isolation and alias controls, shared by both retrieval paths."""

from dataclasses import replace
from pathlib import Path

import pytest

from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.query import (
    EVIDENCE_PACK_SCHEMA,
    RESOLVED_EVIDENCE_PACK_SCHEMA,
    _build_evidence_pack_legacy,
    build_evidence_pack,
    build_memory_map,
    build_resolved_evidence_pack,
    explain,
    render_memory_map_text,
    workspace_vocabulary,
)
from memdsl.view import resolve_view


def workspace(source, mode="report", *, dialect=False):
    ws = Workspace(schema_version="memdsl.workspace.v2", enforcement_mode=mode)
    if dialect:
        ws.registry.load_schema(str(
            Path(__file__).resolve().parents[1] / "examples/dialect/workspace-dialect.memschema.json"
        ))
    ws.add_document(parse_text(source, file="synthetic.mem"))
    return ws


def fact(name, claim, fields=""):
    return (f'fact {name} {{ claim: "{claim}" {fields} '
            f'evidence {{ source: demo quote: "Synthetic." }} }}\n')


def rule(name, fields):
    return (f'boundary {name} {{ rule: "release" force: hard {fields} '
            f'evidence {{ source: demo quote: "Synthetic." }} }}\n')


def ids(hits):
    return [h.declaration.id for h in hits]


@pytest.mark.parametrize("kind", ["fact", "preference", "state"])
def test_scope_precedes_top_one_for_every_project_and_matches_full_scan(kind):
    source = "".join(
        f'{kind} item{i} {{ scope: work{i} claim: "release" '
        + {"preference": "force: strong ", "state": "as_of: 2025-01-01 "}.get(kind, "")
        + 'evidence { source: demo quote: "Synthetic." } }\n'
        for i in range(6)
    )
    ws = workspace(source)
    for i in range(6):
        kwargs = dict(scope=f"work{i}", types=[kind], limit=1)
        indexed = build_evidence_pack(ws, "release", **kwargs)
        scan = _build_evidence_pack_legacy(ws, "release", **kwargs)
        hits = indexed.should + [e.declaration for e in indexed.context]
        assert [d.name for d in hits] == [f"item{i}"]
        assert indexed.trace["candidate_pool_total"] == 1
        assert indexed.trace["filters"]["scope"] == f"work{i}"
        assert "scope_filter" in indexed.trace["indexes_used"]
        assert not indexed.trace["truncated"]
        scan.trace["indexes_used"][0] = "lexical_terms"
        assert scan.as_dict() == indexed.as_dict()


def test_scope_filters_every_lane_and_diagnostics_but_keeps_rules():
    ws = workspace(
        rule("primary", "scope: global") + rule("local", "scope: coast")
        + rule("away", "scope: hill") + rule("draft", "scope: coast status: candidate")
        + fact("local", "release", "scope: coast")
        + fact("draft", "release", "scope: coast status: candidate")
        + fact("away", "release", "scope: hill")
        + fact("awayDraft", "release", "scope: hill status: candidate")
        + fact("awayGlobal", "release", "scope: global")
        + fact("awayShared", "release")
        + 'open_issue pending { scope: coast claim: "release" next_action: "check" }\n'
        + 'open_issue awayQuestion { scope: hill claim: "release" next_action: "check" }\n'
    )
    pack = build_evidence_pack(ws, "release", scope="coast", limit=1)
    assert ids(pack.context) == ["fact:local"]
    assert [d.name for d in pack.must] == ["local", "primary"]
    assert ids(pack.provisional) == ["boundary:draft"]
    assert any("open_issue:pending" in item for item in pack.missing)
    assert "away" not in pack.render_json()
    filtered = build_evidence_pack(ws, "release", types=["fact"], scope="coast", limit=1)
    assert ids(filtered.provisional) == ["fact:draft"]
    assert "away" not in filtered.render_json()
    assert filtered.trace["excluded_by_filters_total"] == 3
    assert [d.name for d in filtered.must] == ["local", "primary"]


def test_must_uses_authoritative_hits_before_budget_and_never_provisional_subjects():
    ws = workspace(
        'entity Fleet { aliases: ["AI lab"] } entity Trial { aliases: ["workshop"] }\n'
        + fact("route", "cyan", "subject: Fleet scope: coast")
        + fact("unverified", "cyan", "subject: Trial scope: coast status: candidate")
        + rule("local", "scope: coast") + rule("everywhere", "scope: global")
        + rule("related", "subject: Fleet") + rule("unrelated", "subject: Trial")
        + rule("trigger", "guard { when_any: [cyan] }")
        + rule("other", "scope: cliff subject: Fleet")
        + rule("hidden", "scope: global access_policy { readers: [curator] }")
    )
    for query, subject, expected in [
        ("cyan", None, ["everywhere", "local", "related", "trigger"]),
        ("AI-lab", None, ["everywhere", "local", "related"]),
        ("unseen", "Fleet", ["everywhere", "local", "related"]),
        ("unseen", None, ["everywhere", "local"]),
    ]:
        pack = build_evidence_pack(
            ws, query, scope="coast", subject=subject, types=["state"], limit=0)
        assert [d.name for d in pack.must] == expected
        assert not pack.context and not pack.provisional
        assert "hidden" not in pack.render_json()


def test_shared_rule_can_be_activated_by_alias_before_a_project_has_facts():
    ws = workspace(
        'entity Fleet { aliases: ["vessel"] }\n'
        + rule("unscoped", "subject: Fleet")
        + rule("remote", "subject: Fleet scope: hill")
    )
    pack = build_evidence_pack(ws, "vessel", scope="coast", limit=0, types=["fact"])
    assert [d.name for d in pack.must] == ["unscoped"]
    assert not build_evidence_pack(ws, "vessels", scope="coast").trace["vocabulary_suggestions"]
    assert not workspace_vocabulary(ws, scope="coast")["subjects"]


@pytest.mark.parametrize("scope", [False, 5, [], "", " ", " coast", "coast "])
def test_invalid_scope_fails_closed(scope):
    ws = workspace(fact("route", "cyan", "scope: coast"))
    with pytest.raises(ValueError, match="scope"):
        build_evidence_pack(ws, "cyan", scope=scope)
    with pytest.raises(ValueError, match="scope"):
        build_resolved_evidence_pack(resolve_view(ws), "cyan", scope=scope)
    with pytest.raises(ValueError, match="scope"):
        workspace_vocabulary(ws, scope=scope)


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_scope_is_exact_and_does_not_advertise_private_or_foreign_records(mode):
    ws = workspace(
        'entity Other { aliases: [greenhouse] }\n'
        'entity Quiet { aliases: [aqueduct] access_policy { readers: [curator] } }\n'
        + fact("remote", "cyan", "scope: Coast subject: Other")
        + fact("denied", "cyan", "scope: coast subject: Quiet access_policy { readers: [curator] }")
        + fact("unavailable", "cyan", "scope: shelf supports: broken")
        + fact("local", "jade", "scope: coast"),
        mode,
    )
    view = resolve_view(ws)
    for query in ("cyan", "greenhous aqueduc", "greenhouse aqueduct"):
        pack = build_resolved_evidence_pack(view, query, scope="coast")
        assert pack.status == "no_match"
        assert not pack.resolved_subjects and not pack.trace["vocabulary_suggestions"]
        assert not pack.quarantine and pack.trace["candidate_pool_total"] == 0
        assert not any(key in pack.render_json() for key in ("remote", "unavailable", "denied"))
    assert workspace_vocabulary(ws, scope="coast")["subjects"] == []
    assert workspace_vocabulary(ws, scope="Coast")["subjects"][0]["symbol"] == "Other"
    trusted = resolve_view(view.compiled, replace(view.context, principal="curator", principal_trusted=True))
    assert ids(build_resolved_evidence_pack(trusted, "aqueduct", scope="coast").context) == ["fact:denied"]


@pytest.mark.parametrize("scope", [None, "coast"])
def test_ascii_alias_controls_with_cjk_and_separator_variants(scope):
    ws = workspace(
        'entity Fleet { aliases: ["AI lab", "me", "art"] }\n'
        + fact("route", "cyan", "subject: Fleet scope: coast")
        + rule("subject", "subject: Fleet")
    )
    for query in ("AI lab", "AI-lab", "AI  lab", "AI‑lab", "查看AI-lab进展", "查看AI lab进展",
                  "AI—lab", "me", "art", "time me"):
        pack = build_evidence_pack(ws, query, scope=scope)
        assert ids(pack.context) == ["fact:route"], query
        assert [d.name for d in pack.must] == ["subject"]
    for query in ("time", "artwork", "party", "timely", "paid AI laboratory", "AI lab2",
                  "repair me2", "_me", "me_3", "mezzanine"):
        pack = build_evidence_pack(ws, query, scope=scope)
        assert not pack.context and not pack.must and not pack.resolved_subjects, query


def test_conflicting_separator_variants_require_exact_alias():
    ws = workspace(
        'entity North { aliases: ["ice field"] } entity South { aliases: ["ice-field"] }\n'
        + fact("blue", "cyan", "subject: North scope: coast")
        + fact("red", "ruby", "subject: South scope: coast")
    )
    for query, names in [("ice-field", ["South"]), ("ice field", ["North"]), ("ice  field", [])]:
        assert build_evidence_pack(ws, query).resolved_subjects == names


def test_shared_dialect_follows_local_authority_only():
    ws = workspace(
        'entity North { aliases: ["ice field"] }\n'
        + fact("blue", "cyan", "subject: North scope: coast")
        + fact("unconfirmed", "cyan", "subject: North scope: cliff status: candidate")
        + '''workspace_dialect.mapping route {
            target: North phrases: ["little workshop"] polarity: positive
            evidence { source: demo quote: "Synthetic." }
        }''',
        dialect=True,
    )
    assert ids(build_evidence_pack(ws, "little workshop", scope="coast").context) == ["fact:blue"]
    assert build_evidence_pack(ws, "little workshop", scope="cliff").resolved_subjects == []
    assert build_evidence_pack(ws, "ice field", scope="cliff").resolved_subjects == []


@pytest.mark.parametrize("mode", ["quarantine", "strict"])
@pytest.mark.parametrize("scope", [None, "coast"])
def test_main_python_query_respects_enforced_authority(mode, scope):
    ws = workspace(
        'entity Private { aliases: ["opaque"] access_policy { readers: [curator] } }\n'
        + fact("secret", "cyan", "scope: coast subject: Private access_policy { readers: [curator] }")
        + fact("suspect", "cyan", "scope: coast supports: missing")
        + fact("expired", "cyan", "scope: coast valid_until: 2000-01-01")
        + rule("unreadable", "scope: global access_policy { readers: [curator] }"),
        mode,
    )
    view = resolve_view(ws)
    expected = build_resolved_evidence_pack(view, "opaque cyan", scope=scope)
    assert expected.status == "quarantined"
    assert not expected.context and not expected.must and not expected.resolved_subjects
    for source in (ws, view.compiled):
        assert workspace_vocabulary(source, scope=scope)["subjects"] == []
        for runner in (build_evidence_pack, _build_evidence_pack_legacy):
            pack = runner(source, "opaque cyan", scope=scope)
            assert pack.schema_version == RESOLVED_EVIDENCE_PACK_SCHEMA
            assert "secret" not in pack.render_json() and "Private" not in pack.render_json()
            pack.trace["indexes_used"][0] = "lexical_terms"
            assert pack.as_dict() == expected.as_dict()


def test_enforced_compiler_block_cannot_fall_back_to_report():
    source = fact("same", "cyan") + fact("same", "ruby")
    blocked = build_evidence_pack(workspace(source, "strict"), "cyan")
    assert blocked.status == "compiler_error" and not blocked.context
    assert "compiler_error" in explain(workspace(source, "strict"), "fact:same")
    assert build_evidence_pack(workspace(source), "cyan").schema_version == EVIDENCE_PACK_SCHEMA


@pytest.mark.parametrize("mode", ["quarantine", "strict"])
def test_map_and_explain_do_not_bypass_enforced_views(mode):
    ws = workspace(
        fact("secret", "hidden", "access_policy { readers: [curator] } conflicts_with: public")
        + fact("broken", "invalid", "supports: missing")
        + fact("expired", "past", "valid_until: 2000-01-01")
        + fact("public", "available", "supports: [secret, expired, broken, neighbor]")
        + fact("neighbor", "open", "supports: public"),
        mode,
    )
    for source in (ws, resolve_view(ws).compiled):
        mapping = build_memory_map(source)
        assert mapping["status"] == "unsupported_view" and not mapping["modules"]
        assert "unsupported_view" in render_memory_map_text(mapping)
        assert "secret" not in str(mapping)
        assert explain(source, "fact:secret") == explain(source, "secret") == "unauthorized"
        assert "quarantined" in explain(source, "fact:broken")
        assert "excluded" in explain(source, "expired")
        public = explain(source, "fact:public")
        assert "available" in public and "supports -> neighbor" in public
        assert "fact:neighbor --supports-->" in public
        assert not any(term in public for term in ("secret", "expired", "broken", "hidden"))
