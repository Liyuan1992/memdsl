"""Tests for the FastMCP wiring. Skipped when the mcp extra is absent."""

import asyncio
import json

import pytest

pytest.importorskip("mcp")

from memdsl.mcp_server import (
    SERVER_INSTRUCTIONS,
    build_mcp_server,
    inspection_payload,
    main,
)
from memdsl.mcp_service import MemdslMCPService, TOOL_NAMES

MEM_SOURCE = """\
module self

entity User {
  kind: Person
  canonical_name: "Sam"
  aliases: ["me", "Sam"]
  status: active
}

boundary schedule.no_meetings_before_10 {
  subject: User
  rule: "Never schedule meetings before 10:00."
  force: hard
  scope: global
  exceptions: [emergency]
  status: active
  guard {
    when_any: ["meeting", "schedule"]
    deny_regex: ["\\\\b0?[0-9]:[0-5][0-9]\\\\b"]
  }
  evidence {
    source: chat
    quote: "Please never book me before ten."
  }
}
"""


def _input_schema(tool):
    return getattr(tool, "inputSchema", getattr(tool, "input_schema", {}))


@pytest.fixture
def workspace_dir(tmp_path):
    path = tmp_path / "memory"
    path.mkdir()
    (path / "self.mem").write_text(MEM_SOURCE, encoding="utf-8")
    return path


@pytest.fixture
def server(workspace_dir):
    return build_mcp_server(service=MemdslMCPService([str(workspace_dir)]))


def test_dedicated_reader_has_a_fixed_tool_set_and_no_prompts(workspace_dir, monkeypatch):
    from memdsl.mcp_server import READ_ONLY_TOOLS, build_read_only_server, inspect_read_only
    monkeypatch.setenv("MEMDSL_MCP_SCOPES", "all")
    paths = [str(workspace_dir)]
    reader = build_read_only_server(paths)
    calls = {
        "memory_catalog": {}, "memory_map": {}, "memory_types": {}, "memory_list": {},
        "memory_query": {"query": "schedule a meeting"},
        "memory_trace": {"anchors": ["boundary:schedule.no_meetings_before_10"]},
        "memory_check": {"task": "schedule a meeting", "candidate": "Meeting at 09:30."},
        "memory_explain": {"id": "boundary:schedule.no_meetings_before_10"},
        "memory_lint": {},
    }
    def snapshot():
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in workspace_dir.rglob("*")}
    before = snapshot()
    assert set(calls) == set(READ_ONLY_TOOLS) == {t.name for t in asyncio.run(reader.list_tools())}
    assert not asyncio.run(reader.list_prompts())
    report = inspect_read_only(paths)
    assert report["ok"] and set(report["tools"]) == set(calls) == set(report["status"]["tools"])
    assert set(report["status"]["scopes"]) == {"read:summary", "read:search"}
    assert report["status"]["write_auto_granted"] is False
    for name, kwargs in calls.items():
        asyncio.run(reader.call_tool(name, kwargs))
    assert snapshot() == before
    with pytest.raises(ValueError):
        build_read_only_server(str(workspace_dir))
    with pytest.raises(ValueError):
        build_read_only_server(paths, parallel_reads=1)


def test_reader_cli_rejects_review_options_and_scope_changes(workspace_dir, capsys, monkeypatch):
    monkeypatch.setenv("MEMDSL_MCP_SCOPES", "write:auto")
    base = ["--read-only", "--inspect", "-w", str(workspace_dir)]
    for options in ([], ["--scopes", "read:summary,read:search"]):
        assert main(base + options) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["ok"] and len(report["tools"]) == 9
        assert report["status"]["write_auto_granted"] is False
    for options in (["--intent-catalog", "missing"], ["--staging", "new"],
                    ["--client", "demo"], ["--scopes", "read:summary"],
                    ["--scopes", "read:summary,read:search,write:candidate"]):
        assert main(base + options) == 2
        assert "read-only" in capsys.readouterr().err


def test_tools_registered(server):
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert len(TOOL_NAMES) == 11
    assert names == set(TOOL_NAMES)


def test_builtin_mcp_read_hints_match_workspace_effects(workspace_dir, server):
    # Use the standalone transport's own service. Embedders can override any
    # operation, so the server must not make this promise for their services.
    from inspect import signature
    transport = build_mcp_server(workspace_paths=[str(workspace_dir)])
    if "annotations" not in signature(transport.tool).parameters:
        pytest.skip("This MCP SDK predates tool annotations")
    calls = {
        "memory_catalog": {},
        "memory_query": {"query": "schedule a meeting"},
        "memory_trace": {"anchors": ["boundary:schedule.no_meetings_before_10"]},
        "memory_check": {"task": "schedule a meeting", "candidate": "Meeting at 09:30."},
        "memory_explain": {"id": "boundary:schedule.no_meetings_before_10"},
        "memory_list": {},
    }
    tools = asyncio.run(transport.list_tools())
    annotated = {tool.name: tool.annotations.model_dump(by_alias=True)
                 for tool in tools if tool.annotations is not None}
    assert set(annotated) == set(calls)
    assert all(h["readOnlyHint"] and h["openWorldHint"] is False for h in annotated.values())
    assert all(tool.annotations is None for tool in asyncio.run(server.list_tools()))

    def directory_state():
        return {p.relative_to(workspace_dir): (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in workspace_dir.rglob("*")}

    before = directory_state()
    for name, args in calls.items():
        asyncio.run(transport.call_tool(name, args))
        assert directory_state() == before


def test_memory_propose_tool_does_not_accept_attestation_fields(server):
    tools = asyncio.run(server.list_tools())
    tool = next(item for item in tools if item.name == "memory_propose")
    properties = _input_schema(tool).get("properties", {})
    assert set(properties) == {"source", "reason"}
    assert not ({"client", "trusted", "verified", "verifier", "scopes"}
                & set(properties))


def test_resources_registered(server):
    resources = asyncio.run(server.list_resources())
    uris = {str(r.uri) for r in resources}
    assert "memdsl://status" in uris
    assert "memdsl://catalog" in uris
    assert "memdsl://map" in uris
    assert "memdsl://types" in uris
    assert "memdsl://files" in uris


def test_catalog_tool_schema_and_prompt_recommend_bounded_navigation(server):
    tools = asyncio.run(server.list_tools())
    catalog = next(item for item in tools if item.name == "memory_catalog")
    properties = _input_schema(catalog).get("properties", {})
    assert {
        "module", "types", "subject", "statuses", "limit", "max_bytes",
        "cursor", "order", "representation",
    } <= set(properties)
    assert "memory_catalog" in SERVER_INSTRUCTIONS
    assert "memory_map once at session start" not in SERVER_INSTRUCTIONS


def test_trace_tool_schema_and_call_are_bounded_and_explicit(server):
    tools = asyncio.run(server.list_tools())
    trace = next(item for item in tools if item.name == "memory_trace")
    properties = _input_schema(trace).get("properties", {})
    assert {
        "anchors", "direction", "relations", "max_depth", "max_nodes",
        "max_edges", "max_bytes", "cursor", "include_provisional",
    } <= set(properties)
    assert "connectivity is not proof" in trace.description
    result = asyncio.run(server.call_tool(
        "memory_trace",
        {"anchors": ["boundary:schedule.no_meetings_before_10"]},
    ))
    text = json.dumps(_as_jsonable(result), ensure_ascii=False, default=str)
    assert "memdsl.mcp.trace.v1" in text


def test_call_memory_catalog_and_read_catalog_resource(server):
    result = asyncio.run(server.call_tool(
        "memory_catalog", {"limit": 1, "max_bytes": 4096}))
    text = json.dumps(_as_jsonable(result), ensure_ascii=False, default=str)
    assert "memdsl.mcp.catalog.v1" in text
    resource = asyncio.run(server.read_resource("memdsl://catalog"))
    payload = json.loads(list(resource)[0].content)
    assert payload["schema_version"] == "memdsl.mcp.catalog.v1"


def test_call_memory_propose_stages_only(server, workspace_dir):
    source = (
        "preference feedback.direct {\n"
        "  subject: User\n"
        "  claim: \"Prefers direct feedback.\"\n"
        "  force: strong\n"
        "  status: active\n"
        "  evidence {\n"
        "    source: chat\n"
        "    quote: \"Just tell me what is wrong.\"\n"
        "  }\n"
        "}\n"
    )
    result = asyncio.run(server.call_tool("memory_propose", {"source": source}))
    text = json.dumps(_as_jsonable(result), ensure_ascii=False, default=str)
    assert "pending_review" in text
    # staged under .memdsl, not served as workspace memory
    assert (workspace_dir / ".memdsl" / "proposals").is_dir()
    status = asyncio.run(server.read_resource("memdsl://status"))
    payload = json.loads(list(status)[0].content)
    assert payload["declarations"] == 2
    assert payload["pending_proposals"] == 1


def test_call_memory_query(server):
    result = asyncio.run(
        server.call_tool("memory_query", {"query": "meetings tomorrow morning"})
    )
    text = json.dumps(_as_jsonable(result), ensure_ascii=False, default=str)
    assert "boundary:schedule.no_meetings_before_10" in text
    assert "must" in text


def test_call_memory_check(server):
    result = asyncio.run(server.call_tool(
        "memory_check",
        {"task": "schedule a meeting", "candidate": "Meeting at 09:30."},
    ))
    text = json.dumps(_as_jsonable(result), ensure_ascii=False, default=str)
    assert "block" in text
    assert "boundary:schedule.no_meetings_before_10" in text


def test_call_memory_types(server):
    result = asyncio.run(server.call_tool("memory_types", {}))
    text = json.dumps(_as_jsonable(result), ensure_ascii=False, default=str)
    assert "memdsl.mcp.types.v1" in text
    assert '"name": "boundary"' in text or "boundary" in text


def test_read_status_resource(server):
    result = asyncio.run(server.read_resource("memdsl://status"))
    blob = list(result)[0]
    payload = json.loads(blob.content)
    assert payload["ok"] is True
    assert payload["server"] == "memdsl"


def test_main_inspect(workspace_dir, capsys):
    code = main(["--inspect", "--workspace", str(workspace_dir)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["status"]["declarations"] == 2
    assert payload["lint"]["errors"] == 0


def test_main_inspect_fails_closed_on_schema_error(tmp_path, capsys):
    workspace = tmp_path / "invalid-schema"
    workspace.mkdir()
    (workspace / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v9",
        "schemas": [],
    }), encoding="utf-8")
    (workspace / "memory.mem").write_text(
        'fact x { claim: "x" status: candidate }', encoding="utf-8")
    code = main(["--inspect", "--workspace", str(workspace)])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["status"]["status"] == "schema_error"
    assert payload["lint"]["status"] == "schema_error"


def test_main_requires_workspace(monkeypatch, capsys):
    monkeypatch.delenv("MEMDSL_WORKSPACE", raising=False)
    assert main(["--inspect"]) == 2


def _as_jsonable(result):
    if isinstance(result, tuple):
        return [_as_jsonable(item) for item in result]
    if isinstance(result, list):
        return [_as_jsonable(item) for item in result]
    if hasattr(result, "model_dump"):
        return result.model_dump()
    return result
