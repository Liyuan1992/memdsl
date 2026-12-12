"""Machine-readable CLI output for lint and the review queue."""

import json

from memdsl.cli import main as cli_main
from memdsl.model import Workspace
from memdsl.review import ReviewStore, staging_dir_for


ENTITY = (
    "entity User {\n"
    "  kind: Person\n"
    "  canonical_name: \"Synthetic\"\n"
    "  status: active\n"
    "}\n"
)

FACT = (
    "fact home.timezone {\n"
    "  subject: User\n"
    "  claim: \"Lives in UTC+8.\"\n"
    "  scope: global\n"
    "  status: active\n"
    "  evidence {\n"
    "    source: chat\n"
    "    quote: \"UTC+8.\"\n"
    "  }\n"
    "}\n"
)

PROPOSAL = (
    "preference schedule.mornings_free {\n"
    "  subject: User\n"
    "  claim: \"Keeps mornings free.\"\n"
    "  force: advisory\n"
    "  scope: personal_routine\n"
    "  status: active\n"
    "  evidence {\n"
    "    source: chat\n"
    "    quote: \"No meetings before noon.\"\n"
    "  }\n"
    "}\n"
)


def _workspace(tmp_path, body):
    root = tmp_path / "memory"
    root.mkdir(exist_ok=True)
    (root / "memory.mem").write_text(
        "module demo\n\n" + ENTITY + "\n" + body, encoding="utf-8")
    return root


def test_candidates_cli_offers_scored_ids_without_changing_the_rule_contract(tmp_path, capsys):
    root = _workspace(tmp_path, FACT)
    cmd = ["candidates", str(root), "--project", "timezone"]
    assert cli_main(cmd + ["-q", "timezone", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == "memdsl.candidates.v1" and result["view_id"]
    assert [r["id"] for r in result["candidates"]] == ["fact:home.timezone"]
    assert all(set(row) == {"id", "score"} for row in result["candidates"])
    assert cli_main(cmd + ["-q", "timezone", "--runtime-role", "guidance", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["candidates"] == []
    assert cli_main(cmd + ["-q", "timezone", "--candidate-id", "fact:missing", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["candidates"] == []
    assert cli_main(cmd + ["-q", "timezone", "--candidate-id", "fact:missing",
                           "--candidate-id", "fact:home.timezone", "--json"]) == 0
    assert [hit["id"] for hit in json.loads(capsys.readouterr().out)["candidates"]] == ["fact:home.timezone"]
    assert cli_main(cmd + ["-q", "8", "--ranking", "bm25", "--json"]) == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)["candidates"]] == ["fact:home.timezone"]
    assert cli_main(cmd + ["-q", "timezone", "--limit", "0", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["candidates"] == []
    assert cli_main(cmd + ["-q", "timezone", "--limit", "-1", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "invalid"
    assert cli_main(cmd + ["-q", "vermilion"]) == 0
    assert capsys.readouterr().out.strip() == "No matching candidates."


def test_check_can_take_structured_task_context_without_changing_the_default(tmp_path, capsys):
    root = _workspace(tmp_path, '''
        boundary docket {
            rule: "Each docket needs a stanza." scope: fictional
            guard { require_any: ["STANZA"] }
            evidence { source: fixture quote: "Label every docket." }
        }''')
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "schema_version": "memdsl.intent_catalog.example.v1", "intents": [{
            "id": "draft_note", "domain": "library", "action": "draft", "object": "form",
            "rule_ids": ["boundary:docket"],
        }],
    }), encoding="utf-8")
    context = tmp_path / "context.json"
    context.write_text('{"domain":"library","action":"draft","object":"form"}', encoding="utf-8")
    args = ["check", str(root), "-t", "Proceed.", "-c", "Ready.", "--json"]
    assert cli_main(args) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "allow"
    assert cli_main(args + ["--intent-catalog", str(catalog), "--intent-context", str(context)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["selected_ids"] == ["boundary:docket"]
    assert result["verdict"] == "block"
    context.write_text('{"confirmed_rule_ids":[]}', encoding="utf-8")
    assert cli_main(args + ["--intent-catalog", str(catalog), "--intent-context", str(context)]) == 2
    assert "context must be" in capsys.readouterr().err


def test_lint_json_reports_a_clean_workspace(tmp_path, capsys):
    root = _workspace(tmp_path, FACT)

    assert cli_main(["lint", str(root), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == "memdsl.lint.v1"
    assert payload["ok"] is True
    assert payload["status"] == "ok"
    assert payload["strict"] is False
    assert payload["declarations"] == 2
    assert payload["errors"] == 0
    assert payload["warnings"] == 0
    assert payload["diagnostics"] == []


def test_lint_json_carries_every_rendered_diagnostic(tmp_path, capsys):
    missing_evidence = (
        "fact home.city {\n"
        "  subject: User\n"
        "  claim: \"Lives in a synthetic city.\"\n"
        "  scope: global\n"
        "  status: active\n"
        "}\n"
    )
    root = _workspace(tmp_path, FACT + "\n" + missing_evidence)

    assert cli_main(["lint", str(root), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["status"] == "errors"
    assert payload["errors"] == 1
    diagnostic = payload["diagnostics"][0]
    assert diagnostic["code"] == "missing_evidence"
    assert diagnostic["severity"] == "error"
    assert diagnostic["decl_id"] == "fact:home.city"
    assert diagnostic["file"].endswith("memory.mem")
    assert diagnostic["line"] > 0

    # The text path reports exactly the same findings.
    assert cli_main(["lint", str(root)]) == 1
    text = capsys.readouterr().out
    assert "missing_evidence" in text
    assert "1 error(s), 0 warning(s)" in text


def test_lint_json_separates_strict_warnings_from_errors(tmp_path, capsys):
    hard_preference = (
        "preference music.no_interruptions {\n"
        "  subject: User\n"
        "  claim: \"Never interrupt when music is playing.\"\n"
        "  force: hard\n"
        "  scope: personal_routine\n"
        "  status: active\n"
        "  evidence {\n"
        "    source: chat\n"
        "    quote: \"Headphones on means do not disturb.\"\n"
        "  }\n"
        "}\n"
    )
    root = _workspace(tmp_path, FACT + "\n" + hard_preference)

    assert cli_main(["lint", str(root), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["status"] == "ok"
    assert payload["errors"] == 0
    assert payload["warnings"] == 1
    assert payload["diagnostics"][0]["code"] == "type_force_mismatch"

    assert cli_main(["lint", str(root), "--json", "--strict"]) == 1
    strict = json.loads(capsys.readouterr().out)
    assert strict["ok"] is False
    assert strict["status"] == "strict_warnings"
    assert strict["strict"] is True
    assert strict["errors"] == 0
    assert strict["warnings"] == 1


def test_review_list_and_show_json_expose_the_pending_queue(tmp_path, capsys):
    root = _workspace(tmp_path, FACT)
    store = ReviewStore(staging_dir_for([str(root)]))

    assert cli_main(["review", "list", str(root), "--json"]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["schema_version"] == "memdsl.review.list.v1"
    assert empty["ok"] is True
    assert empty["filter"] == "pending"
    assert empty["total"] == 0
    assert empty["proposals"] == []

    created = store.create(
        Workspace.load([str(root)]), PROPOSAL, reason="test", client="pytest")
    assert created["ok"] is True
    proposal_id = created["proposal_id"]

    assert cli_main(["review", "list", str(root), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["total"] == 1
    entry = listed["proposals"][0]
    assert entry["id"] == proposal_id
    assert entry["status"] == "pending"
    assert entry["declaration"] == "preference:schedule.mornings_free"
    assert entry["client"] == "pytest"
    # Proposals without a routing snapshot stay explicitly unknown.
    assert entry["route"] == "legacy_unknown"
    assert entry["post_review_verdict"] == ""

    assert cli_main(["review", "show", str(root), proposal_id, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["schema_version"] == "memdsl.review.show.v1"
    assert shown["ok"] is True
    assert shown["proposal"]["id"] == proposal_id
    assert "schedule.mornings_free" in shown["source"]

    assert cli_main(["review", "show", str(root), "missing-id", "--json"]) == 1
    missing = json.loads(capsys.readouterr().out)
    assert missing["ok"] is False
    assert missing["status"] == "not_found"
    assert missing["error"] == "proposal_not_found"


def test_review_json_surfaces_report_an_invalid_audit_log(tmp_path, capsys):
    root = _workspace(tmp_path, FACT)
    store = ReviewStore(staging_dir_for([str(root)]))
    created = store.create(
        Workspace.load([str(root)]), PROPOSAL, reason="test", client="pytest")
    proposal_id = created["proposal_id"]
    (root / ".memdsl" / "audit.log").write_text("{not json}\n", encoding="utf-8")

    for argv in (
            ["review", "list", str(root), "--json"],
            ["review", "show", str(root), proposal_id, "--json"],
    ):
        assert cli_main(argv) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["status"] == "audit_invalid"
        assert payload["details"]
