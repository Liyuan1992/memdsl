"""Force regular-file short reads, read failures, and descriptor exhaustion."""
import builtins
import errno
import os

import pytest

from memdsl import compiler


@pytest.mark.parametrize("short_limit", [7, 4097, 131071])
def test_parallel_fingerprint_consumes_every_short_read(tmp_path, monkeypatch, short_limit):
    monkeypatch.setattr(compiler, "_SOURCE_PARALLEL_THRESHOLD", 1)
    source = tmp_path / "fictional.mem"
    source.write_bytes(bytes(range(256)) * 1045)
    reference = compiler.source_state_signature([str(source)])
    real_open = builtins.open
    counts = []

    class LimitedRead:
        def __enter__(self):
            self.file = real_open(source, "rb", buffering=0)
            return self

        def __exit__(self, *args):
            self.file.close()

        def read(self, requested):
            assert requested > 0
            count = self.file.read(min(requested, short_limit))
            counts.append(len(count))
            return count

    def open_limited(path, mode, *args, **kwargs):
        if path == str(source) and mode == "rb":
            return LimitedRead()
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open_limited)
    assert compiler.source_state_signature([str(source)], parallel_reads=True) == reference
    assert len(counts) > 2 and counts[-1] == 0 and sum(counts) == source.stat().st_size


@pytest.mark.parametrize("fault", ["EACCES", "EMFILE", "custom"])
def test_parallel_fingerprint_keeps_open_errors_and_closes_partial_reads(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(compiler, "_SOURCE_PARALLEL_THRESHOLD", 1)
    source = tmp_path / "fictional.mem"
    source.write_bytes(b"synthetic content")
    reference = compiler.source_state_signature([str(source)])
    real_open = builtins.open
    attempts, closed = [], []

    class HostDenial(Exception):
        pass

    class FailedRead:
        def __enter__(self):
            self.handle = real_open(source, "rb", buffering=0)
            return self

        def __exit__(self, *args):
            self.handle.close()
            closed.append(True)

        def read(self, requested=-1):
            if self.handle.tell() == 0:
                return self.handle.read(3)
            raise OSError(errno.EMFILE, "synthetic read failure")

    def open_with_fault(path, mode, *args, **kwargs):
        if path == str(source) and mode == "rb":
            attempts.append(True)
            if fault == "EACCES":
                raise PermissionError(errno.EACCES, "synthetic permission")
            if fault == "custom":
                raise HostDenial()
            if len(attempts) == 1:
                return FailedRead()
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open_with_fault)
    if fault == "custom":
        with pytest.raises(HostDenial):
            compiler.source_state_signature([str(source)], parallel_reads=True)
        assert len(attempts) == 1
    elif fault == "EACCES":
        assert compiler.source_state_signature([str(source)], parallel_reads=True) == compiler.source_state_signature([str(source)])
        assert len(attempts) == 2
    else:
        assert compiler.source_state_signature([str(source)], parallel_reads=True) == reference
        assert attempts == [True, True] and closed == [True]
