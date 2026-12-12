"""Authority fingerprints must distinguish logical source names and bindings."""
import hashlib
import itertools
import json
import os
from pathlib import Path

import pytest

from memdsl.compiler import COMPILER_CONTRACT_VERSION, compile_workspace, source_state_signature
from memdsl.mcp_service import MemdslMCPService
from memdsl.review import workspace_fingerprint


def fact(name):
    return f'fact {name} {{ claim: "{name} sample." evidence {{ source: synthetic quote: "Sample." }} }}'


def link(path, target, *, directory=False):
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as err:
        if getattr(err, "winerror", None) == 1314:
            pytest.skip("Creating Windows symlinks requires permission")
        raise


def identity(paths):
    return (source_state_signature(paths), workspace_fingerprint(paths),
            compile_workspace(paths).source_fingerprint)


@pytest.mark.parametrize("explicit_files", [False, True])
def test_all_relative_alias_assignments_affect_authority_and_match_next_fresh_read(tmp_path, explicit_files):
    folder = tmp_path / "nested"
    folder.mkdir()
    targets = [folder / "amber.mem", folder / "teal.mem"]
    for target in targets:
        target.write_text(fact(target.stem), encoding="utf-8")
    names = [tmp_path / "one.mem", tmp_path / "two.mem"]
    paths = [str(p) for p in targets + names] if explicit_files else [str(tmp_path)]
    seen = [set(), set(), set()]
    live = None
    for choices in itertools.product(targets, repeat=len(names)):
        for name, target in zip(names, choices):
            if name.is_symlink():
                name.unlink()
            link(name, target.relative_to(tmp_path))
        ids = identity(paths)
        for key, prev in zip(ids, seen):
            assert key not in prev
            prev.add(key)
        if live is None:
            live = MemdslMCPService(paths, scopes="read:search,read:summary")
        cold = MemdslMCPService(paths, scopes="read:search,read:summary")
        assert live.query("amber") == cold.query("amber")
        assert live.status() == cold.status()
        assert live.explain("fact:amber") == cold.explain("fact:amber")
        assert live.catalog() == cold.catalog()
        assert live.list_declarations() == cold.list_declarations()
        assert live.compiled_workspace().source_fingerprint == ids[2]


def test_directory_entry_retarget_of_equal_files_changes_source_identity(tmp_path):
    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
        f = root / "one.mem"
        f.write_text(fact("same"), encoding="utf-8")
        os.utime(f, ns=(1680000000000000000,) * 2)
    pointer = tmp_path / "current"
    link(pointer, roots[0].name, directory=True)
    before = identity([str(pointer)])
    pointer.unlink()
    link(pointer, roots[1].name, directory=True)
    after = identity([str(pointer)])
    assert all(left != right for left, right in zip(before, after))


def test_internal_relative_alias_fingerprints_relocate_and_unlinked_fixture_preserves_wire_shape(tmp_path):
    tmp_path = tmp_path.resolve()
    output = []
    for root in (tmp_path / "a", tmp_path / "b"):
        root.mkdir()
        target = root / "one.mem"
        content = fact("stable").encode("utf-8")
        target.write_bytes(content)
        os.utime(target, ns=(1680000000000000000,) * 2)
        stat = target.stat()
        def digest(v):
            data = json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            return hashlib.sha256(data).hexdigest()
        row = {"path": "root-0/one.mem", "sha256": hashlib.sha256(content).hexdigest()}
        assert workspace_fingerprint([str(root)]) == digest([row])
        assert source_state_signature([str(root)]) == digest({
            "compiler_contract": COMPILER_CONTRACT_VERSION,
            "entries": [{**row, "mtime_ns": stat.st_mtime_ns, "size": stat.st_size}]})
        link(root / "alias.mem", target.name)
        output.append(identity([str(root)]))
    assert output[0] == output[1]


def test_explicit_input_that_the_loader_accepts_must_invalidate_on_its_next_read(tmp_path):
    path = tmp_path / "input.source"
    path.write_text(fact("amber"), encoding="utf-8")
    paths = [str(path)]
    service = MemdslMCPService(paths, scopes="read:summary,read:search")
    assert len(service.query("amber")["evidence_pack"]["context"]) == 1
    before = identity(paths)
    stamp = path.stat()
    path.write_text(fact("green"), encoding="utf-8")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert len(service.query("amber")["evidence_pack"]["context"]) == 0
    assert all(old != new for old, new in zip(before, identity(paths)))


def test_linked_manifest_uses_its_logical_parent_for_relative_schema(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "one.mem").write_text(fact("one"), encoding="utf-8")
    manifest = outside / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": "memdsl.workspace.v1", "schemas": ["types.json"]}), encoding="utf-8")
    link(root / "memdsl.json", Path("..") / "outside" / "manifest.json")
    def schema(name):
        return json.dumps({"name": name, "version": "1", "types": {}})
    actual, phantom = root / "types.json", outside / "types.json"
    actual.write_text(schema("first"), encoding="utf-8")
    phantom.write_text(schema("other"), encoding="utf-8")
    paths = [str(root)]
    before = identity(paths)
    phantom.write_text(schema("ignored"), encoding="utf-8")
    assert identity(paths) == before
    actual.write_text(schema("second"), encoding="utf-8")
    assert all(x != y for x, y in zip(before, identity(paths)))


@pytest.mark.skipif(os.name != "nt", reason="Windows case-insensitive root and file spellings")
def test_case_of_windows_root_and_explicit_entry_does_not_change_binding(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    target = root / "actual.mem"
    target.write_text(fact("amber"), encoding="utf-8")
    alias = root / "pointer.mem"
    link(alias, target.name)
    for entry in (alias, root):
        if not Path(str(entry).upper()).exists():
            pytest.skip("case-sensitive directory")
        assert identity([str(entry)]) == identity([str(entry).upper()])


def test_relocated_directory_alias_and_swapped_sibling_roots(tmp_path):
    observations = []
    for where in ("first-copy", "second-copy"):
        parent = tmp_path / where
        parent.mkdir()
        targets = [parent / "physicalA", parent / "physicalB"]
        aliases = [parent / "mountedA", parent / "mountedB"]
        for index, target in enumerate(targets):
            target.mkdir()
            f = target / "same.mem"
            f.write_text(fact(["amber", "teal"][index]), encoding="utf-8")
            os.utime(f, ns=(1680000000000000000,) * 2)
        layouts = []
        for ordered in (targets, targets[::-1]):
            for name, target in zip(aliases, ordered):
                if name.is_symlink():
                    name.unlink()
                link(name, target.name, directory=True)
            layouts.append(identity([str(a) for a in aliases]))
        assert all(a != b for a, b in zip(*layouts))
        observations.append(layouts)
    assert observations[0] == observations[1]


@pytest.mark.skipif(os.name != "nt", reason="Windows case-insensitive directory spellings")
def test_overlapping_cased_roots_record_each_alias_once(tmp_path):
    root = tmp_path / "Pool"
    nested = root / "Nested"
    nested.mkdir(parents=True)
    if not Path(str(nested).upper()).exists():
        pytest.skip("case-sensitive directory")
    (nested / "amber.mem").write_text(fact("amber"), encoding="utf-8")
    link(nested / "Alias.mem", "amber.mem")
    assert identity([str(root), str(nested)]) == identity([str(root), str(nested).upper()])
