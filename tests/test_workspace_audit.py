"""All fixtures here are fictional and local to the test process."""

import json
from pathlib import Path

import pytest

from memdsl import audit_workspace, declaration_impact
from memdsl._wire import json_size
from memdsl.cli import main
from memdsl.mcp_service import MemdslMCPService


def service(root, text, mode="report"):
    (root / "sample.mem").write_text("module sample\n" + text, encoding="utf-8")
    if mode != "report":
        (root / "memdsl.json").write_text(json.dumps({
            "schema_version": "memdsl.workspace.v2", "schemas": [],
            "linking": {"visibility": "report"}, "enforcement": {"mode": mode},
        }), encoding="utf-8")
    return MemdslMCPService([str(root)])


def fact(name, extra="", scope="harbor", quote="demo"):
    return (f'fact {name} {{ scope: {scope} claim: "Shipment {name}" {extra} '
            f'evidence {{ source: demo quote: "{quote}" source_ref: "example" }} }}\n')


@pytest.mark.parametrize("mode", ["report", "strict", "quarantine"])
def test_revision_and_cross_scope_impact_are_not_implicit_retargeting(tmp_path, mode):
    text = (fact("prior") + fact("next", "supersedes: prior conflicts_with: prior") +
            fact("cost", "depends_on: prior") + fact("lead", "depends_on: cost", "rail") +
            fact("estimate", "depends_on: cost status: candidate") +
            fact("unrelated", "status: archived"))
    svc = service(tmp_path, text, mode)
    view = svc.resolved_view()
    report = audit_workspace(view)
    assert report["records"] == 6 and report["coverage"]["source_reference"] == 3
    assert report["lanes"] == {"authoritative": 3, "excluded": 2, "provisional": 1}
    assert report["links_from_active"]["depends_on"] == 2
    assert report["review"]["active_conflict_pairs"] == 0
    assert report["review"]["direct_inactive_dependency"] == 1
    assert report["review"]["any_inactive_dependency"] == 2
    assert "Shipment" not in json.dumps(report)
    rail = audit_workspace(view, scope="rail")
    assert rail["records"] == rail["review"]["any_inactive_dependency"] == 1
    assert rail["review"]["direct_inactive_dependency"] == 0
    review = declaration_impact(view, "prior")
    assert svc.explain("fact:prior", impact=True) == review
    assert review["lane"] == "excluded" and "superseded" in review["reasons"]
    assert review["counts"] == {"current_successor": 1, "dependent": 2}
    assert [item["id"] for item in review["items"]] == ["fact:next", "fact:cost", "fact:lead"]
    assert review["items"][-1]["depth"] == 2
    assert declaration_impact(view, "lead")["items"][0]["id"] == "fact:prior"
    assert (tmp_path / "sample.mem").read_text(encoding="utf-8") == "module sample\n" + text


def test_impact_stops_at_unreadable_intermediate_and_hides_ambiguity(tmp_path):
    secret = 'access_policy { readers: [keeper] }'
    text = (fact("root") + fact("vault", "depends_on: root " + secret) +
            fact("bridge", "depends_on: vault") + fact("alias", secret) +
            'preference alias { claim: "Synthetic" ' + secret +
            ' evidence { source: demo quote: "Demo" } }')
    for mode in ("report", "strict"):
        svc = service(tmp_path, text, mode)
        assert audit_workspace(svc.resolved_view())["records"] == 2
        result = svc.explain("root", impact=True)
        assert result["total"] == 0 and "vault" not in str(result)
        assert svc.explain("alias", impact=True)["status"] == "not_found"
        assert svc.explain("vault", impact=True)["status"] == "not_found"


def test_multiple_paths_cycles_and_conflicts(tmp_path):
    svc = service(tmp_path, fact("a", "depends_on: c conflicts_with: b") +
                  fact("b", "depends_on: a conflicts_with: a") +
                  fact("c", "depends_on: [a, b]"))
    view = svc.resolved_view()
    assert audit_workspace(view)["review"]["active_conflict_pairs"] == 1
    report = declaration_impact(view, "a")
    assert report["counts"] == {"conflicts_with": 1, "dependent": 2}
    assert [r["depth"] for r in report["items"] if "depth" in r] == [1, 1]


def test_hidden_targets_do_not_reappear_in_declaration_fields(tmp_path):
    svc = service(tmp_path, fact("public", "depends_on: hidden relations { related_to: [open, hidden] }") +
                  fact("hidden", "access_policy { readers: [keeper] }") + fact("open"), "strict")
    result = svc.explain("public")
    assert result["ok"] and "hidden" not in json.dumps(result)
    assert result["declaration"]["relations"] == {"related_to": ["fact:open"]}


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_read_scopes_pagination_and_changed_sources(tmp_path, mode):
    text = "".join(fact(f"i{i:02d}") for i in range(30)) + fact("remote", scope="rail")
    svc = service(tmp_path, text, mode)
    first = svc.list_declarations(scope="harbor", limit=30, max_bytes=2400)
    assert first["ok"] and first["truncated"]
    cursor = first["next_cursor"]
    assert svc.list_declarations(cursor=cursor, scope="rail")["status"] == "cursor_mismatch"
    assert svc.list_declarations(cursor=cursor, scope="harbor", kind="fact")["status"] == "cursor_mismatch"
    assert svc.catalog(scope="rail")["summary"]["declarations_matched"] == 1
    hit = svc.query("Shipment", scope="rail", limit=1)["evidence_pack"]["context"]
    assert [row["id"] for row in hit] == ["fact:remote"]
    page = first
    found = []
    while True:
        assert json_size(page) <= 2400
        found.extend(item["id"] for item in page["items"])
        if not page.get("next_cursor"):
            break
        assert len(found) < 30 and page["items"]
        page = svc.list_declarations(cursor=page["next_cursor"], scope="harbor", max_bytes=2400)
    assert found == [f"fact:i{i:02d}" for i in range(30)]
    (tmp_path / "sample.mem").write_text("module sample\n" + text + fact("fresh"), encoding="utf-8")
    assert svc.list_declarations(scope="harbor", cursor=cursor)["status"] == "cursor_stale"


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_read_budget_preserves_strongest_verdict(tmp_path, mode):
    svc = service(tmp_path, fact("port", quote="演示" * 5000) +
                  'boundary stop { rule: "Stop." scope: global guard { deny_any: [stop] } '
                  'evidence { source: demo quote: "Stop" } }', mode)
    for payload in (svc.explain("port", max_bytes=1024), svc.explain("x" * 3000, max_bytes=1024),
                    svc.check("x" * 5000, "stop", max_bytes=1024)):
        assert json_size(payload) <= 1024
    assert svc.check("x" * 5000, "stop", max_bytes=1024)["status"] == "block"
    assert svc.check("x" * 5000, "clean", max_bytes=1024)["status"] == "needs_review"
    for value in ("", " harbor ", 42):
        for result in (svc.query("port", scope=value), svc.catalog(scope=value),
                       svc.list_declarations(scope=value), svc.check("task", "stop", scope=value)):
            assert not result["ok"]
    for size in (1023, 1048577, 1.5, True, None):
        for result in (svc.explain("port", max_bytes=size), svc.check("task", "stop", max_bytes=size),
                       svc.list_declarations(max_bytes=size)):
            assert result["status"] == "invalid"


def test_quarantine_cannot_mask_visible_block_or_exhaust_list(tmp_path):
    svc = service(tmp_path, fact("port") +
                  'boundary stop { rule: "Stop." scope: global guard { deny_any: [stop] } '
                  'evidence { source: demo quote: "Stop" } }\n' +
                  ''.join('boundary broken' + str(i) +
                          ' { rule: "damaged" scope: global guard { deny_regex: ["["] } '
                          'evidence { source: demo quote: "Demo" } }\n' for i in range(24)),
                  "quarantine")
    assert svc.check("signal", "stop", max_bytes=1024)["status"] == "block"
    result = svc.check("signal", "green", max_bytes=1024)
    assert result["verdict"] == "needs_review" and json_size(result) <= 1024
    page = svc.list_declarations(kind="fact", max_bytes=1600)
    assert page["items"][0]["id"] == "fact:port"
    page = svc.list_declarations(max_bytes=2000)
    assert page["items"] and page["quarantined_matches_truncated"] and json_size(page) <= 2000
    for body in (svc.query("shipment", scope="harbor"), svc.list_declarations(scope="harbor"),
                 svc.catalog(scope="harbor")):
        assert "broken0" not in json.dumps(body)


def test_cli_inventory_impact_and_evaluation(tmp_path, capsys):
    svc = service(tmp_path, fact("anchor") + "".join(
        fact(f"node{i}", "depends_on: anchor") for i in range(50)))
    impact = svc.explain("anchor", impact=True, max_bytes=1024)
    assert impact["total"] == 50 and impact["truncated"] and json_size(impact) <= 1024
    assert main(["audit", str(tmp_path), "--scope", "harbor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["records"] == 51
    assert main(["explain", str(tmp_path), "anchor", "--impact", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 50
    suite = Path(__file__).resolve().parents[1] / "examples" / "retrieval"
    assert main(["eval", "retrieval", str(suite), "--cases", str(suite / "cases.jsonl"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_explicit_legacy_cli_limits_do_not_split_a_rule(tmp_path, capsys):
    service(tmp_path, fact("post", quote="文字" * 5000) +
            'boundary stop { rule: "Stop." scope: global guard { deny_any: [stop] } '
            'evidence { source: demo quote: "Stop" } }')
    for args in (["explain", str(tmp_path), "post"], ["query", str(tmp_path), "-q", "shipment"],
                 ["check", str(tmp_path), "-t", "task" * 500, "-c", "stop"]):
        assert main(args + ["--max-bytes", "1024", "--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "budget_limited" and json_size(result) <= 1024
        if args[0] == "check":
            assert result["verdict"] == "block"
    assert main(["check", str(tmp_path), "-t", "task", "-c", "stop", "--scope", " invalid "]) == 2


@pytest.mark.parametrize("mode", ["report", "strict"])
def test_old_wording_routes_only_to_a_single_readable_current_version(tmp_path, mode):
    text = (fact("alpha").replace("Shipment alpha", "Museum buses depart at dawn") +
            fact("beta", "supersedes: alpha") + fact("latest", "supersedes: beta"))
    svc = service(tmp_path, text, mode)
    for q, options in (("museum", {}), ("museum buses", {"types": ["preference"]}),
                       ("museum buses", {"limit": 0}), ("museum buses", {"subject": "X"})):
        assert not svc.query(q, scope="harbor", **options).get("evidence_pack", {}).get("context")
    query = "Museum buses changed?"
    assert not svc.query(query)["evidence_pack"]["context"]
    pack = svc.query(query, scope="harbor")["evidence_pack"]
    assert [item["id"] for item in pack["context"]] == ["fact:latest"]
    assert pack["search_trace"]["via_revision"] == "fact:latest"
    assert "depart" not in str(pack) and "fact:alpha" not in str(pack)
    assert not pack["context"][0]["matched_terms"]


@pytest.mark.parametrize("extra", [
    "status: archived", "status: retracted", "status: candidate",
    'access_policy { readers: [keeper] }', 'valid_until: "2001-01-01"',
])
def test_revision_lookup_stops_at_unusable_intermediate(tmp_path, extra):
    text = (fact("alpha").replace("Shipment alpha", "Museum buses") +
            fact("beta", "supersedes: alpha " + extra) + fact("latest", "supersedes: beta"))
    svc = service(tmp_path, text, "strict")
    pack = svc.query("Museum buses", scope="harbor")["evidence_pack"]
    assert "fact:latest" not in str(pack["context"])
    assert "via_revision" not in pack["search_trace"]


def test_revision_lookup_never_chooses_a_fork_or_crosses_scopes(tmp_path):
    base = fact("prior").replace("Shipment prior", "Museum buses")
    for other in (fact("one", "supersedes: prior") + fact("two", "supersedes: prior"),
                  fact("elsewhere", "supersedes: prior", "rail") + fact("back", "supersedes: elsewhere"),
                  fact("next", "supersedes: prior") +
                  fact("prev").replace("Shipment prev", "Museum buses") + fact("other", "supersedes: prev")):
        svc = service(tmp_path, base + other)
        pack = svc.query("Museum buses", scope="harbor")["evidence_pack"]
        assert not pack["context"] and "via_revision" not in pack["search_trace"]
