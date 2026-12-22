"""Offline verification and portable assembly of a pure-Python MemDSL wheel.

No code in the inspected distribution is imported. A caller must independently
authenticate the expected wheel digest, version and any source manifest.
The standard library alone is sufficient for this bootstrap module.
"""
from __future__ import annotations

import ast
import base64
import csv
import hashlib
import io
import json
import re
import stat
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Mapping

_ENTRY = b"from memdsl.cli import main\nraise SystemExit(main())\n"


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _record_hash(data):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")


def _version(files):
    nodes = ast.parse(files["memdsl/__init__.py"]).body
    values = [ast.literal_eval(n.value) for n in nodes if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "__version__" for t in n.targets)]
    _require(len(values) == 1 and isinstance(values[0], str)
             and re.fullmatch(r"\d+\.\d+\.\d+", values[0]), "version not explicit")
    return values[0]


def source_id(files: Mapping[str, bytes]) -> str:
    """Stable digest of module names and file digests, independent of ZIP metadata."""
    table = {k: _digest(v) for k, v in files.items() if k.startswith("memdsl/")}
    _require("memdsl/__init__.py" in table and all(k.endswith(".py") for k in table),
             "invalid module list")
    return _digest(json.dumps(table, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8"))


def _check_names(names):
    _require(len(names) == len({name.casefold() for name in names}), "ambiguous archive")
    for name in names:
        path = PurePosixPath(name)
        _require(re.fullmatch(r"[a-zA-Z0-9._/-]+", name) and str(path) == name
                 and not path.is_absolute() and ".." not in path.parts
                 and all(not part.endswith(".") and not re.fullmatch(
                     r"(?i)con|prn|aux|nul|com[1-9]|lpt[1-9]", part.split(".")[0])
                     for part in path.parts), "unsafe package member")


def read_bundle(data: bytes) -> dict:
    """Read a bounded distribution into memory. Never extract archive paths."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        _check_names(archive.namelist())
        entries = archive.infolist()
        _require(len(entries) <= 4096 and sum(f.file_size for f in entries) <= 128 << 20,
                 "package exceeds inspection limits")
        for row in entries:
            kind = stat.S_IFMT(row.external_attr >> 16)
            _require(row.orig_filename == row.filename and not row.is_dir()
                     and kind in (0, stat.S_IFREG), "unexpected package file type")
        return {f.filename: archive.read(f) for f in entries}


def _verify_record(files, record):
    _require(record in files, "missing wheel record")
    rows = list(csv.reader(io.StringIO(files[record].decode("utf-8")), strict=True))
    _require(len(rows) == len(files) and all(len(row) == 3 for row in rows)
             and {row[0] for row in rows} == set(files), "incomplete wheel record")
    for name, h, n in rows:
        if name == record:
            _require(not h and not n, "bad record self-entry")
        else:
            value = files[name]
            _require(str(len(value)) == n and _record_hash(value) == h, "invalid wheel member")


def _layout(files, version):
    _check_names(files)
    dist = "memdsl-" + version + ".dist-info/"
    _require(_version(files) == version and dist + "licenses/LICENSE" in files
             and dist + "METADATA" in files and dist + "WHEEL" in files,
             "inconsistent MemDSL distribution")
    _require(all((key.startswith("memdsl/") and key.endswith(".py"))
                 or key.startswith(dist) for key in files), "unexpected reader member")
    metadata = BytesParser().parsebytes(files[dist + "METADATA"])
    _require(metadata.get_all("Name") == ["memdsl"] and metadata.get_all("Version") == [version],
             "inconsistent version")
    optional = re.compile(r""";\s*(?:\([^()]*\)\s+and\s+)?extra\s*==\s*(['"])[\w.-]+\1\s*$""")
    _require(all(optional.search(spec)
                 for spec in metadata.get_all("Requires-Dist", [])),
             "new runtime dependency requires review")
    wheel = BytesParser().parsebytes(files[dist + "WHEEL"])
    _require(wheel.get("Root-Is-Purelib", "").lower() == "true"
             and wheel.get_all("Tag") == ["py3-none-any"], "unsupported wheel")
    _verify_record(files, dist + "RECORD")


def verified_wheel(data: bytes, *, version: str, sha256: str) -> dict:
    """Verify an independently pinned wheel and produce a portable file set.

    All members, including shared documentation, are checked against RECORD.
    Only Python modules and metadata are kept. RECORD is rebuilt for that set.
    """
    _require(re.fullmatch(r"\d+\.\d+\.\d+", version) and _digest(data) == sha256,
             "wheel changed")
    files = read_bundle(data)
    dist = "memdsl-" + version + ".dist-info/"
    record = dist + "RECORD"
    _verify_record(files, record)
    payload = {}
    for key, value in files.items():
        if key == record:
            continue
        if key.startswith(("memdsl/", dist)):
            payload[key] = value
        else:
            _require(key.startswith("memdsl-" + version + ".data/data/share/doc/"),
                     "unexpected wheel layout")
    rows = [[key, _record_hash(value), str(len(value))] for key, value in sorted(payload.items())]
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerows([*rows, [record, "", ""]])
    payload[record] = out.getvalue().encode()
    _layout(payload, version)
    return payload


def reader_bytes(payload: Mapping[str, bytes]) -> bytes:
    """Build a reproducible CLI zipapp from verified_wheel() output."""
    version = _version(payload)
    _layout(payload, version)
    files = dict(payload)
    files["LICENSE"] = payload[f"memdsl-{version}.dist-info/licenses/LICENSE"]
    files["__main__.py"] = _ENTRY
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for key, data in sorted(files.items()):
            member = zipfile.ZipInfo(key)
            member.create_system = 0
            archive.writestr(member, data, zipfile.ZIP_DEFLATED, 9)
    return out.getvalue()


def verify_installation(lib: Path, reader: Path, *, version: str, module_id: str) -> int:
    """Compare the installed sources and portable reader with one reviewed module ID.

    This verifies module identity and the reader layout. Use an independent
    archive digest to bind metadata and packaging as well.
    """
    folder = Path(lib) / "memdsl"
    _require(folder.resolve(strict=True) == folder.absolute(), "redirected module directory")
    worker = {}
    for path in folder.rglob("*"):
        _require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)(),
                 "redirected module")
        if path.is_file():
            worker[path.relative_to(lib).as_posix()] = path.read_bytes()
    view = read_bundle(Path(reader).read_bytes())
    _require(_version(view) == _version(worker) == version, "consumer versions differ")
    _require(source_id(view) == source_id(worker) == module_id, "consumer sources differ")
    _require(view.pop("__main__.py", None) == _ENTRY and
             view.pop("LICENSE", None) == view[f"memdsl-{version}.dist-info/licenses/LICENSE"],
             "unexpected launcher or license")
    _layout(view, version)
    return len(worker)
