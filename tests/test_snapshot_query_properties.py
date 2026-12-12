"""A reused service and a fresh one must agree after every read-context change."""

import datetime as dt
import itertools
import json
import mmap
import os
from collections import Counter
from difflib import SequenceMatcher

import pytest

from memdsl.compiler import compile_workspace
from memdsl.mcp_server import _TransportService
from memdsl.mcp_service import MemdslMCPService
from memdsl.model import Workspace
from memdsl.parser import parse_text
from memdsl.query import build_evidence_pack


@pytest.mark.parametrize("extra", ["", "山", "a" * 210, "🍋" * 205])
def test_fuzzy_bound_preserves_qualifying_scores_and_prefixes(extra):
    from memdsl.query import _suggestion_score

    words = ["".join(parts) for n in range(1, 5) for parts in itertools.product("a山", repeat=n)]
    words.extend(["kitten", "sitten", "kit" + "xyz" * 100, "kit", "abracadabra"])
    for left, suffix in itertools.product(words, repeat=2):
        right = suffix + extra
        if min(len(left), len(right)) >= 3 and (left.startswith(right) or right.startswith(left)):
            expected = (0.95, "prefix")
        else:
            expected = (SequenceMatcher(None, left, right).ratio(), "edit_distance")
        actual = _suggestion_score(left, right, Counter(left))
        assert (actual if actual[0] >= 0.72 else None) == (expected if expected[0] >= 0.72 else None)


@pytest.mark.parametrize("service_type", [MemdslMCPService, _TransportService])
def test_snapshot_alias_results_are_isolated_between_public_queries(tmp_path, service_type):
    path = tmp_path / "names.mem"
    path.write_text('entity Lantern { aliases: ["cinnabar"] }', encoding="utf8")
    service = service_type([str(path)], scopes="read:search")
    for _ in range(3):
        pack = service.query("cinnabar")
        symbols = pack["evidence_pack"]["search_trace"]["matched_aliases"]["cinnabar"]
        assert symbols == ["Lantern"]
        symbols.clear()
    path.write_text('entity Candle { aliases: ["cinnabar"] }', encoding="utf8")
    refreshed = service.query("cinnabar")["evidence_pack"]
    assert refreshed["search_trace"]["matched_aliases"]["cinnabar"] == ["Candle"]


@pytest.mark.parametrize("service_type", [MemdslMCPService, _TransportService])
@pytest.mark.parametrize("counts", [(1, 2, 1), (2, 1, 3), (1, 3, 2)])
def test_reconfigured_root_multiplicity_matches_fresh_load(tmp_path, service_type, counts):
    source = tmp_path / "palette.mem"
    source.write_text('fact color { claim: "Synthetic ochre." }', encoding="utf8")
    service = service_type([str(source)] * counts[0])
    for count in counts:
        service.workspace_paths[:] = [str(source)] * count
        observed = service.compiled_workspace().occurrences_by_id["fact:color"]
        fresh = Workspace.load(service.workspace_paths)
        assert len(observed) == len(fresh.declarations) == count


@pytest.mark.parametrize("service_type", [MemdslMCPService, _TransportService])
def test_reconfigured_identical_files_report_the_selected_origin(tmp_path, service_type):
    paths = []
    for folder in ("east", "west"):
        target = tmp_path / folder / "palette.mem"
        target.parent.mkdir()
        target.write_text('fact shade { claim: "Synthetic coral." }', encoding="utf8")
        os.utime(target, ns=(1_750_000_000_000_000_000,) * 2)
        paths.append(str(target))
    service = service_type(paths[:1])
    for path in (paths[0], paths[1], paths[0]):
        service.workspace_paths[:] = [path]
        assert service.compiled_workspace().by_type["fact"][0].file == path


@pytest.mark.parametrize("flush", [False, True])
def test_open_mapping_updates_are_visible_to_a_reused_service(tmp_path, flush):
    source = tmp_path / "synthetic.mem"
    source.write_bytes(b'fact color { claim: "amber" evidence { source: demo quote: "Palette." } }')
    service = _TransportService([str(tmp_path)], scopes="read:search")
    assert service.explain("fact:color")["declaration"]["claim"] == "amber"
    initial = source.stat()
    with source.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapping:
        start = mapping.find(b"amber")
        for value in (b"coral", b"ivory", b"amber"):
            mapping[start:start + len(value)] = value
            if flush:
                mapping.flush()
            if source.stat().st_mtime_ns != initial.st_mtime_ns:
                os.utime(source, ns=(initial.st_atime_ns, initial.st_mtime_ns))
            assert source.stat().st_size == initial.st_size
            assert service.explain("fact:color")["declaration"]["claim"] == value.decode("ascii")


@pytest.mark.parametrize("service_type", (MemdslMCPService, _TransportService))
def test_cached_query_matches_fresh_service_across_source_principal_and_day(
    tmp_path, monkeypatch, service_type,
):
    source = tmp_path / "synthetic.mem"
    template = '''
state marker {
  claim: "synthetic marker VALUE"
  lifecycle { status: active as_of: 2030-05-04 valid_until: 2030-05-05 }
  access_policy { readers: [reader] }
  evidence { source: synthetic quote: "fictional marker" }
}
'''
    (tmp_path / "memdsl.json").write_text(json.dumps({
        "schema_version": "memdsl.workspace.v2", "schemas": [],
        "linking": {"visibility": "report"},
        "enforcement": {"mode": "strict"},
    }), encoding="utf8")
    service = service_type([str(tmp_path)], scopes="read:search")
    day = dt.date(2030, 5, 5)

    class ClockDate(dt.date):
        @classmethod
        def today(cls):
            return day

    monkeypatch.setattr(dt, "date", ClockDate)
    source.write_text(template.replace("VALUE", "first"), encoding="utf8")
    original = source.stat()
    for word, day_offset, principal, trusted, roles in itertools.product(
        ("first", "later"), (0, 1), ("reader", "guest"), (True, False),
        (frozenset(), frozenset({"reader"})),
    ):
        # Both spellings have equal length; restore the timestamp as well.
        source.write_text(template.replace("VALUE", word), encoding="utf8")
        os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
        day = ClockDate(2030, 5, 5 + day_offset)
        service.principal = principal
        service.principal_trusted = trusted
        service.principal_roles = roles
        fresh = MemdslMCPService(
            [str(tmp_path)], scopes="read:search", principal=principal,
            principal_trusted=trusted, principal_roles=roles,
        )
        result = service.query(word)
        assert result == fresh.query(word)
        contexts = result["evidence_pack"]["context"]
        visible = trusted and (principal == "reader" or "reader" in roles) and day_offset == 0
        assert [item["id"] for item in contexts] == (["state:marker"] if visible else [])


def test_reload_retries_edits_between_read_and_cache_publication(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.mem"
    load = Workspace.load
    for changes in range(5):
        tokens = iter(("amber", "coral", "ivory", "jade", "ochre"))
        def write_next():
            color = next(tokens)
            source.write_text(
                f'fact marker {{ claim: "{color}" evidence {{ source: synthetic quote: "{color}" }} }}',
                encoding="utf8",
            )
            return color

        expected = write_next()
        edits = 0

        def load_during_edit(paths):
            nonlocal edits, expected
            workspace = load(paths)
            if edits < changes:
                expected = write_next()
                edits += 1
            return workspace

        monkeypatch.setattr(Workspace, "load", staticmethod(load_during_edit))
        service = MemdslMCPService([str(tmp_path)], scopes="read:search")
        result = service.explain("fact:marker")
        if changes >= 3:
            assert result["status"] == "parse_error"
            assert "retry" in result["error"]
        else:
            assert result["declaration"]["claim"] == expected
        # Once the file settles, a previously failed attempt must recover.
        monkeypatch.setattr(Workspace, "load", load)
        assert service.explain("fact:marker")["declaration"]["claim"] == expected


def test_workspace_passthrough_preserves_disk_fingerprint(tmp_path):
    class WrappedService(MemdslMCPService):
        def workspace(self):
            return super().workspace()

    (tmp_path / "synthetic.mem").write_text('fact item { claim: "fiction" }', encoding="utf8")
    direct, wrapped = [cls([str(tmp_path)]) for cls in (MemdslMCPService, WrappedService)]
    assert direct.query("fiction") == wrapped.query("fiction")


def test_class_level_workspace_provider_is_honored(tmp_path, monkeypatch):
    injected = Workspace()
    injected.add_document(parse_text('fact injected { claim: "fiction" }'))
    monkeypatch.setattr(MemdslMCPService, "workspace", lambda self: injected)
    service = MemdslMCPService([str(tmp_path)])
    assert service.compiled_workspace().workspace is injected
    assert service.query("fiction")["evidence_pack"]["context"][0]["id"] == "fact:injected"


def test_indexed_candidates_recheck_live_model_text_and_lifecycle(tmp_path):
    for old, new in (("peach", "pear"), ("梨汁", "桃汁"), ("salt", "")):
        ws = Workspace()
        ws.add_document(parse_text(f'fact item {{ claim: "{old}" }}'))
        handle = compile_workspace(ws)
        assert build_evidence_pack(handle, old).context
        ws.declarations[0].fields["claim"] = new
        assert not build_evidence_pack(handle, old).context

    (tmp_path / "synthetic.mem").write_text('fact marker { claim: "peach" }', encoding="utf8")
    service = MemdslMCPService([str(tmp_path)])
    assert service.query("peach")["evidence_pack"]["context"]
    service.workspace().declarations[0].fields["status"] = "archived"
    assert not service.query("peach")["evidence_pack"]["context"]
