"""Compare service cold compile, hot reads and one-file edits on synthetic data.

    python benchmarks/source_reload.py --sizes 1000 10000 --files 100 --repeats 5

Use the same Python and PYTHONPATH pointing at each checkout's src directory.
Timings include source verification and compilation, excluding startup, file
generation and the edit itself. No data is read from an existing workspace.
"""

import argparse
import gc
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

from memdsl.mcp_service import MemdslMCPService


def seed(base, count, files):
    for n in range(files):
        rows = [f"module demo.m{n}"]
        for i in range(n, count, files):
            rows.append(
                f'fact item{i} {{ claim: "Guide visitor {i} to the main exhibition gallery. 展馆的来访安排" '
                f'scope: "project:team{i % 6}" tags: ["garden", "hall"] status: active '
                f'as_of: 2025-05-04 evidence {{ source: notes quote: "synthetic note {i}" }} }}')
        (base / f"f{n}.mem").write_text("\n".join(rows) + "\n", encoding="utf8")


def measure(base, count, files, repeats):
    seed(base, count, files)
    target = base / "f0.mem"
    times = {"cold_ms": [], "hot_ms": [], "one_file_ms": []}

    def timed(key, service):
        gc.collect()
        start = time.perf_counter()
        result = service.compiled_workspace()
        times[key].append(1000 * (time.perf_counter() - start))
        return result

    for i in range(repeats):
        service = MemdslMCPService([str(base)])
        first = timed("cold_ms", service)
        assert len(first.workspace.declarations) == count
        hot = timed("hot_ms", service)
        assert hot is first
        old, new = (b"main", b"east") if i % 2 == 0 else (b"east", b"main")
        stamp = target.stat()
        target.write_bytes(target.read_bytes().replace(old, new, 1))
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        changed = timed("one_file_ms", service)
        assert changed.source_fingerprint != first.source_fingerprint
        assert new.decode() in changed.workspace.by_id("fact:item0").fields["claim"]
        assert old.decode() in first.workspace.by_id("fact:item0").fields["claim"]
        del service, changed, first, hot
    return dict(records=count, files=files, **{
        key: round(statistics.median(samples), 2) for key, samples in times.items()
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[1000, 10000])
    parser.add_argument("--files", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if min(args.repeats, args.files, *args.sizes) <= 0:
        parser.error("all parameters must be positive")
    results = []
    for size in args.sizes:
        with tempfile.TemporaryDirectory() as tmp:
            results.append(measure(Path(tmp), size, min(size, args.files), args.repeats))
    print(json.dumps(dict(platform=sys.platform, python=platform.python_version(),
                          repeats=args.repeats, medians=results), indent=2))


if __name__ == "__main__":
    main()
