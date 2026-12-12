"""Properties of bounded directory decoding and canonical Windows names."""
import os

import pytest

from memdsl import _source_paths, compiler


@pytest.mark.skipif(os.name != "nt", reason="native Windows directory records")
def test_multipage_directory_names_are_fresh_and_cannot_be_mutated_by_callers(tmp_path):
    reader = _source_paths._windows_directory_reader()
    if reader is None:
        pytest.skip("bulk directory information unavailable")
    for i in range(750):
        (tmp_path / f"unrelated-{i:04d}.bin").touch()
    folder = tmp_path / "zz-folder"
    folder.mkdir()
    source = tmp_path / "zz-one.mem"
    source.touch()
    for _ in range(2):
        directories, files = reader(str(tmp_path))
        assert directories == [folder.name]
        assert files == [source.name]
        directories.clear()
        files.clear()

    moved = source.with_suffix(".txt")
    stamp = tmp_path.stat()
    source.rename(moved)
    os.utime(tmp_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert reader(str(tmp_path)) == ([folder.name], [])
    moved.rename(source)
    assert reader(str(tmp_path)) == ([folder.name], [source.name])


def test_each_canonical_path_observation_matches_current_realpath(tmp_path):
    folder = tmp_path / "ordinary"
    folder.mkdir()
    source = folder / "item.mem"
    source.touch()
    target = tmp_path / "target.mem"
    target.touch()
    forms = [str(source), str(source).upper(), str(folder / "absent.mem"), str(folder / ".." / target.name), source]
    for value in forms:
        assert compiler._canonical_local_path(value) == os.path.realpath(value)
    source.unlink()
    try:
        source.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    assert compiler._canonical_local_path(str(source)) == os.path.realpath(target)
