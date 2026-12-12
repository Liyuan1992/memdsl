"""A file resource label resolves as a decimal index or a literal file name."""
import asyncio
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote

import pytest

from memdsl.mcp_service import MemdslMCPService


@pytest.fixture
def source_files(tmp_path):
    for name, claim in (("a.mem", "Morning"), ("².mem", "Noon"), ("猫.mem", "Evening")):
        (tmp_path / name).write_text(
            f'fact sample{claim} {{ claim: "{claim}" status: active '
            f'evidence {{ source: fixture quote: "{claim}" }} }}\n', encoding="utf-8")
    service = MemdslMCPService([str(tmp_path)], scopes="read:summary")
    files = [Path(row["path"]) for row in service.list_files()["files"]]
    return service, files


def file_labels():
    for padding in ("", "0", "０٠", "०" * 5000):
        for one in ("1", "１", "١", "۱", "१", "𝟙"):
            yield padding + one, 1
    for label in ("0" * 5000, "０" * 5000):
        yield label, 0
    for label in ("3", "9" * 5000, "²", "₃", "①", "²１", "Ⅳ", "unlisted.mem"):
        yield label, None


def test_file_label_resolution(source_files):
    service, files = source_files
    for index, path in enumerate(files):
        expected = service.read_file(str(index))
        assert service.read_file(path.name) == service.read_file(str(path)) == expected
    for label, index in file_labels():
        result = service.read_file(label)
        if index is None:
            assert result["status"] == "not_found" and result["file_id"] == label
        else:
            assert result == service.read_file(str(index))


def test_file_labels_through_stdio(source_files):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    _, files = source_files

    async def exercise():
        server = StdioServerParameters(
            command=sys.executable, env=dict(os.environ),
            args=["-m", "memdsl.mcp_server", "-w", str(files[0].parent), "--scopes", "read:summary"])
        async with stdio_client(server) as streams, ClientSession(*streams) as client:
            await client.initialize()
            labels = list(file_labels())
            labels.extend((path.name, i) for i, path in enumerate(files))
            for label, index in labels:
                resource = await client.read_resource("memdsl://file/" + quote(label, safe=""))
                text = resource.contents[0].text
                if index is None:
                    payload = json.loads(text)
                    assert payload["file_id"] == label and payload["status"] == "not_found"
                else:
                    assert text == files[index].read_text("utf-8")

    asyncio.run(exercise())
