"""Equivalent full source discovery for buffered and portable directory reads."""
import os
import subprocess
import sys

import pytest

from memdsl import _source_paths, compiler


def members(root, *, optimized):
    return sorted(os.path.join(directory, name)
                  for directory, _, names in _source_paths.source_directories(str(root), parallel_reads=optimized)
                  for name in names if name.endswith(".mem"))


def test_source_directory_discovery_rechecks_unrelated_directories_and_names(tmp_path):
    nested = tmp_path / "fiction.mem" / "not-a-source"
    nested.mkdir(parents=True)
    (nested / "表🟢.mem").write_text("fictional", encoding="utf-8")
    for index in range(650):  # span multiple native result buffers
        (tmp_path / f"item-{index:04}.unrelated").touch()
    target = tmp_path / "item-0600.unrelated"
    changed = tmp_path / "item-0600.mem"
    for destination in (changed, target):
        (target if destination == changed else changed).rename(destination)
        assert members(tmp_path, optimized=True) == members(tmp_path, optimized=False)
        assert compiler.source_state_signature([tmp_path], parallel_reads=True) == compiler.source_state_signature([tmp_path])


def test_subtree_fallback_and_changed_directory_link_follow_os_walk(tmp_path, monkeypatch):
    nested = tmp_path / "branch"
    nested.mkdir()
    (nested / "inner.mem").touch()
    queried = []

    def listing(folder):
        queried.append(folder)
        return (["branch"], []) if folder == str(tmp_path) else None

    monkeypatch.setattr(_source_paths, "_windows_directory_reader", lambda: listing)
    assert members(tmp_path, optimized=True) == members(tmp_path, optimized=False)
    assert queried == [str(tmp_path), str(nested)]
    outside = tmp_path / "independent"
    outside.mkdir()
    (outside / "other.mem").touch()
    it = _source_paths.source_directories(str(tmp_path), parallel_reads=True)
    assert next(it)[0] == str(tmp_path)
    nested.rename(tmp_path / "old")
    try:
        nested.symlink_to(outside, target_is_directory=True)
    except OSError as err:
        if getattr(err, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    assert list(it) == []


def test_cached_labels_observe_current_absolute_target_and_root(tmp_path):
    parent = tmp_path / "root"
    parent.mkdir()
    old = parent / "item.mem"
    old.touch()
    other = tmp_path / "new"
    other.touch()
    roots = [os.path.realpath(parent)]
    before = compiler._fingerprint_label(str(old), roots)
    assert compiler._fingerprint_label(str(old), roots) == before
    old.unlink()
    try:
        old.symlink_to(other)
    except OSError as err:
        if getattr(err, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    assert compiler._fingerprint_label(str(old), roots) == _source_paths.path_label(os.path.realpath(old), roots)
    assert compiler._fingerprint_label(str(old), roots) != before
    assert compiler._fingerprint_label(str(old), [os.path.realpath(tmp_path)]) == "root-0/new"


def test_os_walk_handles_audit_directory_denial_without_reading(tmp_path, monkeypatch):
    def denied(_folder):
        raise PermissionError("fictional directory restriction")

    def unexpected(_folder):
        pytest.fail("opened a directory denied by the audit hook")

    monkeypatch.setattr(os, "scandir", denied)
    monkeypatch.setattr(_source_paths, "_windows_directory_reader", lambda: unexpected)
    assert members(tmp_path, optimized=True) == []


def test_actual_audit_events_and_errors_match_walk_on_normal_and_fallback_directories(tmp_path):
    (tmp_path / "branch").mkdir()
    (tmp_path / "branch" / "inner.mem").touch()
    (tmp_path / "outer.mem").touch()
    script = """
import os, sys
from memdsl import _source_paths as paths

root = sys.argv[1]
branch = os.path.join(root, "branch")
def read(folder):
    if folder == root:
        return ["branch"], ["outer.mem"]
    raise PermissionError("fictional native driver restriction")
paths._windows_directory_reader = lambda: read
events = []
rule = None
def audit(event, args):
    if event in ("os.walk", "os.scandir"):
        item = (event, args[0])
        events.append(item)
        if rule and item == rule[:2]:
            raise rule[2]("fictional audit restriction")
sys.addaudithook(audit)
def observe(walker):
    events.clear()
    try:
        result = list(walker(root))
    except Exception as err:
        result = type(err)
    return result, list(events)
for rule in (None, ("os.walk", root, PermissionError), ("os.scandir", root, PermissionError),
             ("os.scandir", branch, PermissionError), ("os.scandir", branch, RuntimeError)):
    assert observe(os.walk) == observe(lambda path: paths.source_directories(path, parallel_reads=True))
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path)], check=True)


@pytest.mark.skipif(os.name != "nt", reason="host policies for the optional Windows API")
def test_custom_audit_hook_can_deny_ctypes_while_allowing_ordinary_source_loading(tmp_path):
    (tmp_path / "synthetic.mem").write_text('fact fictional { claim: "sample" }')
    script = """
import sys
from memdsl import _source_paths
from memdsl.model import Workspace

class DeniedByHost(Exception):
    pass
root = sys.argv[1]
seen = set()
def audit(event, args):
    if event == denied:
        seen.add(event)
        raise DeniedByHost(event)
denied = "ctypes.dlopen"
sys.addaudithook(audit)
for denied in ("ctypes.dlopen", "ctypes.create_string_buffer"):
    _source_paths._windows_directory_reader.cache_clear()
    assert [d.name for d in Workspace.load([root]).declarations] == ["fictional"]
    assert denied in seen
denied = "os.scandir"
try:
    Workspace.load([root])
except DeniedByHost as exc:
    assert exc.args == (denied,)
else:
    raise AssertionError("directory permission denial was lost")
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path)], check=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows directory driver")
def test_native_reader_falls_back_for_reparse_points_and_releases_handles(tmp_path):
    reader = _source_paths._windows_directory_reader()
    if reader is None:
        pytest.skip("Windows bulk directory info unavailable")
    source = tmp_path / "ordinary.mem"
    source.touch()
    assert reader(str(tmp_path)) == ([], [source.name])
    assert members(tmp_path, optimized=True) == [str(source)]
    try:
        (tmp_path / "missing.mem").symlink_to(tmp_path / "absent")
    except OSError as err:
        if getattr(err, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    assert reader(str(tmp_path)) is None
    assert members(tmp_path, optimized=True) == members(tmp_path, optimized=False)
