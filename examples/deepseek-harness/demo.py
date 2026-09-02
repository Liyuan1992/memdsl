"""Run the fictional Alex workspace through the memdsl MCP stdio server."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _payload(result: object) -> dict:
    structured = getattr(
        result, "structuredContent", getattr(result, "structured_content", None)
    )
    if isinstance(structured, dict):
        return structured
    for item in getattr(result, "content", []):
        text = getattr(item, "text", "")
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"message": text}
    raise RuntimeError("MCP result did not contain text or JSON")


async def main() -> None:
    workspace = Path(__file__).resolve().parents[1] / "alex"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "memdsl.mcp_server",
            "--workspace",
            str(workspace),
            "--scopes",
            "read:summary,read:search",
        ],
    )
    with open(os.devnull, "w", encoding="utf-8") as errlog:
        async with stdio_client(parameters, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                query = _payload(
                    await session.call_tool(
                        "memory_query",
                        {"query": "draft a public blog post about aurora"},
                    )
                )
                proposed_result = await session.call_tool(
                    "memory_propose",
                    {
                        "source": (
                            "fact demo.unreviewed {\n"
                            "  subject: User\n"
                            "  claim: \"Synthetic proposal\"\n"
                            "  status: active\n"
                            "}\n"
                        ),
                        "reason": "DeepSeek Harness synthetic demo",
                    },
                )
                proposed = _payload(proposed_result)

    must = query["evidence_pack"]["must"]
    output = {
        "server": "memdsl",
        "tools_count": len(tools.tools),
        "harness_tools": [
            "mcp__memdsl__memory_catalog",
            "mcp__memdsl__memory_query",
            "mcp__memdsl__memory_propose",
        ],
        "query_status": query["status"],
        "must_apply": [item["id"] for item in must],
        "proposal_denied": bool(
            getattr(
                proposed_result,
                "isError",
                getattr(proposed_result, "is_error", False),
            )
        ),
        "proposal_error": proposed.get("error", proposed.get("message", "")),
        "configured_scopes": ["read:summary", "read:search"],
        "authority": "approved declarations only; proposals require human review",
    }
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
