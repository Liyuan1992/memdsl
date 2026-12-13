"""Synthetic file reloads must agree with independent, uncached compiles."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from memdsl import compiler, parser
from memdsl.compiler import compile_workspace
from memdsl.mcp_service import MemdslMCPService
from memdsl.schema import SchemaError


def test_atom_fields_and_errors_match_unpacked_scanner():
    class PlainText(str):
        pass

    def parse(text):
        try:
            return parser.parse_text(text)
        except parser.ParseError as exc:
            return exc.file, exc.line, str(exc)

    for value in ("open", "开放", "2026-02-03", "x)", "x(y(z))", "(a\nb)", "atom:tail",
                  "value#comment\n", '[x, ["y"]]', 'value"str"', "foo {}"):
        for context in ("name:%s", "module name:%s", "fact f { name:%s }",
                        "fact f { a: [name:%s] }", "fact f { other { name:%s } }",
                        "fact f { status: active status:%s }"):
            source = context % value
            for end in range(len(source) + 1):
                prefix = source[:end]
                assert parse(prefix) == parse(PlainText(prefix))


def test_service_reuses_only_unchanged_syntax_and_rebuilds_links(tmp_path, monkeypatch):
    fixed = tmp_path / "fixed.mem"
    changed = tmp_path / "other.mem"
    fixed.write_text(
        'module north\nuse gallery\nfact note { claim: "hall" tags: [a,[b]] '
        'depends_on: target evidence { source: notes quote: "hall" } }', encoding="utf8")
    changed.write_text('module south\nfact target { claim: "east" }', encoding="utf8")
    paths = [str(tmp_path)]
    service = MemdslMCPService(paths)
    old = service.compiled_workspace()
    # A host may hold on to mutable records. A later compile must not share them.
    doc = old.workspace.documents[0]
    doc.uses.clear()
    doc.module_statements.clear()
    doc.declarations[0].fields["tags"][1].append("extra")
    doc.declarations[0].fields["evidence"]["source"] = "edited"

    parsed = []
    original = parser.parse_text

    def observe(text, file):
        parsed.append(Path(file).name)
        return original(text, file=file)

    monkeypatch.setattr(parser, "parse_text", observe)
    stamp = changed.stat()
    changed.write_bytes(changed.read_bytes().replace(b"east", b"west"))
    os.utime(changed, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    new = service.compiled_workspace()
    assert parsed == ["other.mem"]
    assert old.workspace.by_id("target").claim_text == "east"
    assert new.workspace.by_id("target").claim_text == "west"
    assert new.workspace.by_id("note").fields["tags"] == ["a", ["b"]]
    assert new.workspace.by_id("note").evidence["source"] == "notes"

    (tmp_path / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [],
        "linking": {"visibility": "strict"},
    }), encoding="utf8")
    strict = service.compiled_workspace()
    assert parsed == ["other.mem"]
    assert strict.linking_visibility == "strict"
    assert strict.outgoing["fact:note"][0].status == "visibility_violation"
    assert strict.source_fingerprint != new.source_fingerprint
    fresh = compile_workspace(paths)
    assert strict.source_fingerprint == fresh.source_fingerprint
    assert strict.workspace.documents == fresh.workspace.documents
    assert strict.diagnostics == fresh.diagnostics
    assert strict.outgoing == fresh.outgoing


def test_invalid_reload_and_renamed_or_removed_source_do_not_resurrect_records(tmp_path):
    source = tmp_path / "one.mem"
    source.write_text("fact one {}", encoding="utf8")
    extra = tmp_path / "extra.mem"
    extra.write_text("fact two {}", encoding="utf8")
    service = MemdslMCPService([str(tmp_path)])
    old = service.compiled_workspace()
    source.write_text("fact one {", encoding="utf8")
    with pytest.raises(parser.ParseError):
        service.compiled_workspace()
    source.write_text("fact new {}", encoding="utf8")
    extra.unlink()
    renamed = source.rename(tmp_path / "renamed.mem")
    new = service.compiled_workspace()
    assert [r.name for r in old.declarations] == ["two", "one"]
    assert [(r.name, r.file) for r in new.declarations] == [("new", str(renamed))]
    assert new.source_fingerprint == compile_workspace([str(tmp_path)]).source_fingerprint


def test_parallel_reloads_build_independent_records(tmp_path, monkeypatch):
    (tmp_path / "stable.mem").write_text('fact stable { tags: [[x]] }', encoding="utf8")
    edited = tmp_path / "other.mem"
    edited.write_text('fact initial {}', encoding="utf8")
    service = MemdslMCPService([str(tmp_path)])
    service.compiled_workspace()
    original = parser.parse_text
    barrier = Barrier(2, timeout=10)

    def wait_for_both(text, file):
        if Path(file) == edited:
            barrier.wait()
        return original(text, file=file)

    monkeypatch.setattr(parser, "parse_text", wait_for_both)
    edited.write_text("fact changed {}", encoding="utf8")
    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(lambda _: service.compiled_workspace(), (1, 2))
    assert left.source_fingerprint == right.source_fingerprint
    left.workspace.by_id("stable").fields["tags"][0].append("extra")
    assert right.workspace.by_id("stable").fields["tags"] == [["x"]]


def test_serial_and_parallel_signatures_match_portable_walk(tmp_path, monkeypatch):
    nested = tmp_path / "sub.mem"
    nested.mkdir()
    for i in range(132):
        folder = (tmp_path, nested)[i % 2]
        (folder / f"item{i}.mem").write_text(f"fact item{i} {{}}", encoding="utf8")
    (tmp_path / "ignored.txt").write_text("unrelated", encoding="utf8")
    paths = [str(tmp_path), str(nested)]
    signature = compiler.source_state_signature(paths, parallel_reads=True)
    assert signature == compiler.source_state_signature(paths)
    monkeypatch.setattr(compiler, "_final_path", None)
    monkeypatch.setattr(compiler, "source_directories", lambda path, **_: os.walk(path))
    assert signature == compiler.source_state_signature(paths)


def test_schema_downgrade_rejects_previously_cached_explicit_edges(tmp_path):
    manifest = tmp_path / "memdsl.json"
    manifest.write_text(json.dumps({
        "schema_version": "memdsl.workspace.v3", "schemas": [],
        "linking": {"visibility": "report"}, "enforcement": {"mode": "report"},
        "features": {"explicit_edges": "experimental-v1"},
    }), encoding="utf8")
    source = tmp_path / "links.mem"
    source.write_text(
        'relation_edge link { relation: supports lifecycle { status: active } }\n'
        'relation_edge_event change { edge: "relation_edge:link" action: retract }',
        encoding="utf8")
    service = MemdslMCPService([str(tmp_path)])
    before = service.compiled_workspace()
    assert before.workspace.explicit_edges[0].name == "link"
    assert before.workspace.edge_events[0].name == "change"
    manifest.unlink()
    with pytest.raises(SchemaError, match="requires memdsl.workspace.v3"):
        service.compiled_workspace()
