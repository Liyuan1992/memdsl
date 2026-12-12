"""The host opt-in adds a transport for activity records, not a new rule executor."""
from copy import deepcopy
from dataclasses import replace
from datetime import date
from pathlib import Path
import asyncio
import json

import pytest

from memdsl.applicability import check_record, record_worlds
from memdsl.mcp_service import INTENT_TOOL_NAMES, TOOL_NAMES, MCPScopeError, MemdslMCPService


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "semantic-check"
HOST_SCOPES = "read:summary,read:search,host:intent"
ISSUE = "boxoffice.issue_pass"
COUNT = "boxoffice.count_sales"
TASK = "Reconcile the sales, even though the clerk mentioned an admission pass."


@pytest.fixture
def world(tmp_path):
    source = tmp_path / "playhouse.mem"
    source.write_bytes((EXAMPLE / "memory.mem").read_bytes())
    catalog = json.loads((EXAMPLE / "catalog.json").read_text("utf-8"))
    service = MemdslMCPService([str(tmp_path)], scopes=HOST_SCOPES, intent_catalog=catalog, client_name="desk")
    return service, catalog, source


def bind(service, worlds, **kwargs):
    request = service.bind_intent(TASK)
    assert request["status"] == "options"
    return service.bind_intent(TASK, worlds=worlds, request_id=request["request_id"], **kwargs)


@pytest.mark.parametrize("scopes,supplied,enabled", [
    (HOST_SCOPES, True, True), (HOST_SCOPES, False, False), ("read:search", True, False),
    ("host:intent", True, False), ("read:summary,host:intent", True, False),
])
def test_optional_tool_discovery_and_scope_gates(world, scopes, supplied, enabled):
    pytest.importorskip("mcp")
    from memdsl.mcp_server import build_mcp_server
    _, catalog, source = world
    setup = dict(workspace_paths=[str(source)], scopes=scopes, intent_catalog=catalog if supplied else None)
    service = MemdslMCPService(**setup)
    names = set(service.tool_names)
    registry = {t.name: t for t in asyncio.run(build_mcp_server(**setup).list_tools())}
    assert names == set(registry) == set(TOOL_NAMES + (INTENT_TOOL_NAMES if enabled else ()))
    if enabled:
        assert bind(service, [[COUNT]])["status"] == "bound"
        switch = registry["memory_bind_intent"].input_schema["properties"]["include_descriptions"]
        assert switch["type"] == "boolean" and switch["default"] is False
    elif supplied:
        with pytest.raises(MCPScopeError):
            service.bind_intent(TASK)
        with pytest.raises(MCPScopeError):
            service.bind_intent(TASK, include_descriptions=True)
        with pytest.raises(MCPScopeError):
            service.check_record(TASK, "draft", record={})
    else:
        assert service.bind_intent(TASK)["status"] == "invalid"


@pytest.mark.parametrize("worlds,disposition,clean", [
    ([[ISSUE]], {}, "block"), ([[COUNT]], {}, "allow"),
    ([[COUNT], [ISSUE]], {}, "needs_review"), ([[]], {}, "needs_review"),
    ([[]], {"no_activity": True}, "allow"), ([[]], {"out_of_scope": True}, "allow"),
])
def test_recorded_mcp_results_equal_sdk_across_drafts(world, worlds, disposition, clean):
    service, catalog, _ = world
    record = bind(service, worlds, **disposition)["record"]
    view = service.resolved_view()
    assert bind(service, worlds[::-1], **disposition)["record"] == record
    for draft in ("plain", "SEAT", "VOID-PRINT", "SEAT VOID-PRINT"):
        expected = check_record(view, TASK, draft, catalog=catalog, record=record)
        actual = service.check_record(TASK, draft, record=record)
        assert actual["applicability"] == expected and actual["status"] == expected["verdict"]
        assert "boundary:house.no_void_print" in expected["selected_ids"]
        if draft == "plain":
            assert actual["status"] == clean
        if "VOID-PRINT" in draft:
            assert actual["status"] == "block"


def test_legacy_checker_compatibility_and_bound_inputs(world):
    service, catalog, source = world
    default = MemdslMCPService([str(source)])
    before = default.check(TASK, "plain")
    record = bind(service, [[COUNT]])["record"]
    assert service.check(TASK, "plain") == before == default.check(TASK, "plain")
    assert bind(service, [["boundary:pass.seat"]])["status"] == "invalid"
    assert service.check_record(TASK+" updated", "plain", record=record)["status"] == "invalid"
    assert bind(service, [[COUNT]], no_activity=True)["status"] == "invalid"
    options = service.bind_intent(TASK)
    modified = deepcopy(record)
    modified["worlds"][0]["activities"] = [ISSUE]
    assert service.check_record(TASK, "plain", record=modified)["status"] == "invalid"
    for injected in ({"exceptions": ["standing-event"]}, {"confirmed_rule_ids": []}, {"principal": "owner"}):
        assert service.check_record(TASK, "plain", record=dict(record, **injected))["status"] == "invalid"
    actor = MemdslMCPService([str(source.parent)], scopes=HOST_SCOPES, intent_catalog=catalog, client_name="other")
    assert actor.check_record(TASK, "plain", record=record)["status"] == "invalid"
    altered = deepcopy(catalog)
    altered["global_rule_ids"] = []
    other_catalog = MemdslMCPService([str(source.parent)], scopes=HOST_SCOPES, intent_catalog=altered, client_name="desk")
    assert other_catalog.check_record(TASK, "plain", record=record)["status"] == "invalid"
    source.write_text(source.read_text("utf-8") + '\nfact timestamp { claim: "new fictional record" status: active }\n',
                      encoding="utf-8")
    assert service.bind_intent(TASK, worlds=[[COUNT]], request_id=options["request_id"])["status"] == "invalid"
    assert service.check_record(TASK, "plain", record=record)["status"] == "invalid"


def test_restricted_catalog_references_and_globals_stay_private(world):
    _, catalog, source = world
    (source.parent / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [], "linking": {"visibility": "report"},
        "enforcement": {"mode": "quarantine"},
    }), encoding="utf-8")
    with source.open("a", encoding="utf-8") as f:
        f.write("""
boundary concealed.rule {
  rule: "Fictional private marker."
  force: hard scope: global status: active
  access_policy { readers: [specialist] }
  guard { deny_any: ["hidden-token"] }
  evidence { source: fictional quote: "Sealed." }
}
""")
    catalog["intents"].append(dict(id="restricted.activity", domain="restricted-vocabulary", action="x", object="x",
                                   rule_ids=["boundary:concealed.rule"]))
    service = MemdslMCPService([str(source.parent)], scopes=HOST_SCOPES, intent_catalog=catalog, client_name="desk")
    denied = bind(service, [["restricted.activity"]])
    unknown = bind(service, [["missing.activity"]])
    assert denied == unknown and denied["status"] == "invalid"
    # Even a structurally correct record from the public SDK cannot disclose
    # or select a hidden activity on this MCP read view.
    forged = record_worlds(service.resolved_view(), TASK, catalog=catalog,
                           worlds=[["restricted.activity"]], provenance="desk")
    assert service.check_record(TASK, "plain", record=forged)["status"] == "invalid"
    rec = bind(service, [[]], no_activity=True)["record"]
    options = service.bind_intent(TASK, include_descriptions=True)
    response = service.check_record(TASK, "plain", record=rec)
    assert response["status"] == "needs_review"
    assert service.check_record(TASK, "VOID-PRINT", record=rec)["status"] == "block"
    for hidden in ("restricted.activity", "restricted-vocabulary", "concealed.rule", "hidden-token"):
        assert hidden not in json.dumps([options, denied, response])


@pytest.mark.parametrize("reverse", [False, True])
def test_activity_descriptions_follow_visible_ids_and_leave_bindings_unchanged(world, reverse):
    _, catalog, source = world
    entries = catalog["intents"][:2]
    entries[0]["id"], entries[1]["id"] = ("a7", "a1") if reverse else ("a1", "a7")
    entries[0]["domain"] = "Box office"
    entries[0]["internal_note"] = "fixture-private-catalog-note"
    catalog["intents"] = entries[::-1] + catalog["intents"][2:]
    service = MemdslMCPService([str(source)], scopes=HOST_SCOPES, intent_catalog=catalog)
    original = service.bind_intent(TASK)
    assert service.bind_intent(TASK, include_descriptions=False) == original
    assert list(original) == ["ok", "schema_version", "status", "request_id", "activity_ids"]
    detailed = service.bind_intent(TASK, include_descriptions=True)
    assert detailed.pop("activities") == [
        {k: entry[k] for k in ("id", "domain", "action", "object")}
        for entry in sorted(catalog["intents"], key=lambda entry: entry["id"])
    ]
    assert detailed == original
    for entry in entries:
        record = bind(service, [[entry["id"]]])["record"]
        assert service.bind_intent(TASK, worlds=[[entry["id"]]], request_id=detailed["request_id"])["record"] == record
        assert service.check_record(TASK, "plain", record=record)["status"] == ("block" if entry["rule_ids"] else "allow")
    assert service.bind_intent(TASK, include_descriptions="true")["status"] == "invalid"
    assert service.bind_intent(TASK, worlds=[[]], request_id=detailed["request_id"], include_descriptions=True)["status"] == "invalid"


def test_older_injected_host_service_can_keep_its_bind_signature(world):
    pytest.importorskip("mcp")
    from memdsl.mcp_server import build_mcp_server
    _, catalog, source = world
    calls = []

    class ExistingService(MemdslMCPService):
        def bind_intent(self, task, *, worlds=None, request_id="", no_activity=False, out_of_scope=False):
            calls.append(task)
            return {"ok": True}

    svc = ExistingService([str(source)], scopes=HOST_SCOPES, intent_catalog=catalog)
    server = build_mcp_server(svc)
    for params in ({"task": TASK}, {"task": TASK, "include_descriptions": False}):
        asyncio.run(server.call_tool("memory_bind_intent", params))
    assert calls == [TASK, TASK]


def test_as_of_cutoff_invalidates_old_binding_before_enforcing_expired_rule(world, monkeypatch):
    from memdsl import mcp_service
    _, catalog, source = world
    (source.parent / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [], "linking": {"visibility":"report"},
        "enforcement":{"mode":"quarantine"},
    }), encoding="utf-8")
    source.write_text(source.read_text("utf-8").replace(
        "boundary pass.seat {", 'boundary pass.seat {\n lifecycle { status: active valid_until: " 2025-01-01 " }'),
        encoding="utf-8")
    service = MemdslMCPService([str(source.parent)], scopes=HOST_SCOPES, intent_catalog=catalog)
    original = mcp_service._default_context
    today = date(2025, 1, 1)
    monkeypatch.setattr(mcp_service, "_default_context", lambda c: replace(original(c), as_of=today))
    record = bind(service, [[ISSUE]])["record"]
    assert service.check_record(TASK, "plain", record=record)["status"] == "block"
    today = date(2025, 1, 2)
    assert ISSUE not in service.bind_intent(TASK)["activity_ids"]
    assert ISSUE not in json.dumps(service.bind_intent(TASK, include_descriptions=True))
    assert service.check_record(TASK, "plain", record=record)["status"] == "invalid"


def test_quarantined_source_cannot_be_released_by_withdrawal(world):
    _, catalog, source = world
    (source.parent / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [], "linking": {"visibility":"report"},
        "enforcement":{"mode":"quarantine"},
    }), encoding="utf-8")
    source.write_text(source.read_text("utf-8").replace(
        "boundary pass.seat {", "boundary pass.seat {\n relations { supports: missing_source }"),
        encoding="utf-8")
    svc = MemdslMCPService([str(source.parent)], scopes=HOST_SCOPES, intent_catalog=catalog)
    assert "boundary:pass.seat" in {d.id for d in svc.resolved_view().quarantined}
    assert ISSUE not in svc.bind_intent(TASK)["activity_ids"]
    assert ISSUE not in json.dumps(svc.bind_intent(TASK, include_descriptions=True))
    record = bind(svc, [[]], no_activity=True)["record"]
    result = svc.check_record(TASK, "plain", record=record)
    assert result["status"] == "needs_review" and "unavailable_reference" in result["applicability"]["unresolved"]
    assert "boundary:pass.seat" not in json.dumps(result)
