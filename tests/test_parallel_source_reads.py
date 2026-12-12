"""The bounded standalone reader remains equivalent to the serial signature."""
import builtins
from concurrent.futures import ThreadPoolExecutor
import errno
import threading
from unittest.mock import patch

from memdsl import compiler


def test_parallel_file_groups_preserve_serial_results_across_mutations(tmp_path):
    files = [tmp_path / f"part{i:03d}.mem" for i in range(136)]
    for i, file in enumerate(files):
        file.write_bytes(f"fictional source {i}".encode("ascii"))
    paths = [str(tmp_path)]
    def signature(parallel):
        return compiler.source_state_signature(paths, parallel_reads=parallel)
    for size in (0, 1, 131071, 131072, 131073, 262144):
        files[-1].write_bytes(b"x" * size)
        expected = signature(False)
        assert signature(True) == expected
    with ThreadPoolExecutor(max_workers=4) as callers:
        assert list(callers.map(signature, (True,) * 8)) == [expected] * 8


def test_worker_failure_and_descriptor_exhaustion_fall_back_to_the_caller(tmp_path):
    for i in range(130):
        (tmp_path / f"item{i}.mem").write_bytes(b"fictional")
    paths = [str(tmp_path)]
    expected = compiler.source_state_signature(paths)
    def no_workers(*args, **kwargs):
        raise RuntimeError("new worker refused")
    with patch.object(ThreadPoolExecutor, "submit", no_workers):
        assert compiler.source_state_signature(paths, parallel_reads=True) == expected
    caller = threading.get_ident()
    regular_open = builtins.open
    def limited(*args, **kwargs):
        if threading.get_ident() != caller:
            raise OSError(errno.EMFILE, "too many open files")
        return regular_open(*args, **kwargs)
    with patch("builtins.open", limited):
        assert compiler.source_state_signature(paths, parallel_reads=True) == expected
