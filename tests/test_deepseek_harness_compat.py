from pathlib import Path

import pytest

from memdsl.mcp_service import MCPScopeError, MemdslMCPService, TOOL_NAMES


ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "examples" / "deepseek-harness" / "memdsl.cordis.yml"


def test_harness_overlay_is_read_only_and_uses_official_mcp_bridge_shape():
    text = OVERLAY.read_text(encoding="utf-8")
    assert "name: '@deepseek-ai/dsh-mcp-client'" in text
    assert "serverName: memdsl" in text
    assert "transport: stdio" in text
    assert "command: memdsl-mcp" in text
    assert "read:summary,read:search" in text
    assert "write:candidate" not in text
    assert "failOnStartupError: true" in text


def test_harness_tool_contract_queries_but_cannot_propose():
    service = MemdslMCPService(
        [str(ROOT / "examples" / "alex")],
        scopes="read:summary,read:search",
    )
    assert {
        "memory_catalog",
        "memory_query",
        "memory_trace",
        "memory_explain",
        "memory_check",
    } <= set(TOOL_NAMES)
    catalog = service.catalog(limit=5, max_bytes=8192)
    assert catalog["schema_version"] == "memdsl.mcp.catalog.v1"
    query = service.query("aurora public privacy")
    assert query["schema_version"] == "memdsl.mcp.query.v1"
    with pytest.raises(MCPScopeError, match="write:candidate"):
        service.propose("fact synthetic.denied { claim: \"Never staged.\" }")
