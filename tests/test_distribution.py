"""The distribution verifier reads synthetic wheels without importing them."""
import base64
import csv
import hashlib
import io
import zipfile

import pytest

from memdsl.distribution import (
    read_bundle, reader_bytes, source_id, verified_wheel, verify_installation,
)

VERSION = "1.2.3"
DIST = f"memdsl-{VERSION}.dist-info/"
INIT = "memdsl/__init__.py"


def archive(items):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as out:
        for name, value in items.items():
            out.writestr(name, value)
    return buffer.getvalue()


def wheel(*, dependency="", broken=False, injected=None):
    files = {INIT: b'__version__ = "1.2.3"\nraise AssertionError("never import")\n',
             DIST + "WHEEL": b"Root-Is-Purelib: true\nTag: py3-none-any\n",
             DIST + "licenses/LICENSE": b"Synthetic fixture",
             DIST + "METADATA": ("Name: memdsl\nVersion: 1.2.3\n" + dependency).encode(),
             "memdsl-1.2.3.data/data/share/doc/read.md": b"Notes"}
    if injected:
        files[injected] = b"unexpected"
    output = io.StringIO()
    writer = csv.writer(output)
    for name, value in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(value).digest()).decode().rstrip("=")
        writer.writerow([name, "sha256=" + digest, str(len(value))])
    writer.writerow([DIST + "RECORD", "", ""])
    files[DIST + "RECORD"] = output.getvalue().encode()
    if broken:
        files[INIT] += b"\n"
    return archive(files)


def verify(data):
    return verified_wheel(data, version=VERSION, sha256=hashlib.sha256(data).hexdigest())


def test_verified_portable_install(tmp_path):
    payload = verify(wheel(dependency="Requires-Dist: test; (python_version < '4') and extra == 'dev'\n"))
    assert all("share/doc" not in k for k in payload)
    module_id = source_id(payload)
    result = reader_bytes(payload)
    assert result == reader_bytes(dict(reversed(list(payload.items()))))
    reader = tmp_path / "reader.pyz"
    reader.write_bytes(result)
    (tmp_path / INIT).parent.mkdir()
    (tmp_path / INIT).write_bytes(payload[INIT])
    assert verify_installation(tmp_path, reader, version=VERSION, module_id=module_id) == 1
    files = read_bundle(result)
    files["__main__.py"] += b"\n"
    reader.write_bytes(archive(files))
    with pytest.raises(ValueError, match="launcher"):
        verify_installation(tmp_path, reader, version=VERSION, module_id=module_id)
    reader.write_bytes(result)
    (tmp_path / INIT).write_bytes(payload[INIT] + b"\n")
    with pytest.raises(ValueError, match="consumer sources"):
        verify_installation(tmp_path, reader, version=VERSION, module_id=module_id)


@pytest.mark.parametrize("name", [
    "../outside", "memdsl/a/../inside.py", "memdsl/MOD.dat", "memdsl/aux.py",
    "memdsl/__INIT__.py", "memdsl/.hidden/key", "other/module.py",
])
def test_reject_unreviewed_layout(name):
    with pytest.raises(ValueError):
        verify(wheel(injected=name))


def test_verify_digest_record_and_dependency():
    with pytest.raises(ValueError, match="wheel changed"):
        verified_wheel(wheel(), version=VERSION, sha256="wrong")
    with pytest.raises(ValueError, match="invalid wheel member"):
        verify(wheel(broken=True))
    for spec in ("Requires-Dist: example\n",
                 "Requires-Dist: example; extra == 'dev' or python_version < '6'\n"):
        with pytest.raises(ValueError, match="dependency"):
            verify(wheel(dependency=spec))
