"""Behavioral properties for historical integration, build and example fixes."""

from itertools import permutations, product
import hashlib
import re
from pathlib import Path
import runpy
import shutil
import sys
from types import ModuleType, SimpleNamespace

from hatchling.builders.sdist import SdistBuilder
from packaging.requirements import Requirement
import pytest
try:
    import tomllib
except ImportError:
    import tomli as tomllib


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("available", [("v1",), ("v2",), ("v1", "v2")])
def test_sdk_registration_for_each_supported_import_layout(monkeypatch, available):
    """38db99e. Both SDK import layouts expose the same registration contract."""
    from memdsl.mcp_server import build_mcp_server
    from memdsl.mcp_service import TOOL_NAMES

    class Recorder:
        def __init__(self, *args, **kwargs):
            self.tools = set()

        def tool(self, name):
            self.tools.add(name)
            return lambda function: function

        def resource(self, *args, **kwargs):
            return lambda function: function

        prompt = resource

    for name in ("mcp", "mcp.server"):
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    for version, name, api in (
        ("v1", "mcp.server.fastmcp", "FastMCP"),
        ("v2", "mcp.server.mcpserver", "MCPServer"),
    ):
        module = ModuleType(name)
        if version in available:
            setattr(module, api, Recorder)
        monkeypatch.setitem(sys.modules, name, module)
    server = build_mcp_server(service=object())
    assert server.tools == set(TOOL_NAMES)


@pytest.mark.parametrize("configured,bold", list(product((False, True), repeat=2)))
def test_renderer_font_search_respects_configured_system_root(tmp_path, monkeypatch, configured, bold):
    """f463e85. Only an explicitly configured system root produces absolute font probes."""
    font = SimpleNamespace(truetype=lambda name, size: name)
    monkeypatch.setitem(sys.modules, "PIL", SimpleNamespace(Image=None, ImageDraw=None, ImageFont=font))
    renderer = runpy.run_path(str(ROOT / "examples" / "deepseek-harness" / "render_demo_gif.py"))
    monkeypatch.delenv("WINDIR", raising=False)
    if configured:
        monkeypatch.setenv("WINDIR", str(tmp_path))
    observed = []

    def record_probe(path):
        observed.append(path)
        return True

    monkeypatch.setattr(Path, "exists", record_probe)
    selected = renderer["_font"](14, bold=bold)
    expected = Path("CascadiaMono.ttf")
    if configured:
        expected = tmp_path / "Fonts" / expected
    assert observed == [expected]
    assert selected == str(expected)


def test_canonical_baseline_digest_tracks_content_independent_of_platform_and_order():
    """bd0b471 and 2d87af7. File order and checkout EOL preserve canonical identity."""
    baseline = runpy.run_path(str(ROOT / "benchmarks" / "phase_minus_one_baseline.py"))
    digest = baseline["canonical_source_digest"]
    files = [("a.py", b"1\n2\n"), ("b.py", b"3\n"), ("c.py", b"4")]
    expected = digest(files)
    for order in permutations(files):
        for crlf in product((False, True), repeat=3):
            encodings = [(name, data.replace(b"\n", b"\r\n") if convert else data)
                         for (name, data), convert in zip(order, crlf)]
            assert digest(encodings) == expected
            name, data = encodings[0]
            assert digest([(name, data + b"x"), *encodings[1:]]) != expected
    validate = baseline["validate_runtime_identity"]
    version = baseline["EXPECTED_MEMDSL_VERSION"]
    checksum = baseline["EXPECTED_RUNTIME_SOURCE_SHA256"]
    assert validate(version, checksum) is None
    for wrong_version, wrong_checksum in ((version + ".0", checksum), (version, expected), ("1.2.3", expected)):
        with pytest.raises(RuntimeError):
            validate(wrong_version, wrong_checksum)


@pytest.mark.parametrize("minor", range(9, 14))
def test_one_build_backend_selected_per_supported_interpreter(minor):
    """5eddc89. Both dependency groups select exactly one compatible backend."""
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for section in (metadata["build-system"]["requires"], metadata["project"]["optional-dependencies"]["dev"]):
        requirements = (r for r in map(Requirement, section) if r.name == "hatchling")
        selected = [
            str(r.specifier) for r in requirements
            if r.marker is None or r.marker.evaluate({"python_version": f"3.{minor}"})
        ]
        assert selected == ["==1.27.0" if minor == 9 else "==1.31.0"]


@pytest.mark.parametrize("tree", (".cff-venv", "data", "logs", "tmp"))
def test_package_membership_independent_of_local_output_trees(tmp_path, tree):
    """47ae79f and local recovery. Adding outputs preserves the packaged source set."""
    shutil.copyfile(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    (tmp_path / "README.md").write_text("Synthetic project.\n", encoding="utf-8")

    def members():
        return {Path(item.relative_path).as_posix()
                for item in SdistBuilder(str(tmp_path)).recurse_included_files()}

    before = members()
    for depth, filename in product(("", "working/nested"), ("note.txt", "sample.json")):
        file = tmp_path / tree / depth / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("synthetic\n", encoding="utf-8")
    assert "README.md" in before
    assert members() == before


@pytest.mark.parametrize("relative", (
    "benchmarks/phase_minus_one_baseline.py", "docs/baselines/phase_minus_one_0.6.0.json",
    "docs/baselines/PHASE_MINUS_ONE_SCALE_BASELINE.md",
))
def test_frozen_baseline_hash_matches_canonical_bytes(relative):
    """bd0b471. Hash each baseline artifact as canonical LF source bytes."""
    release = runpy.run_path(str(ROOT / "scripts" / "release_checks.py"))
    content = (ROOT / relative).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(content).hexdigest() == release["FROZEN_BASELINE_HASHES"][relative]


def test_required_document_members_are_complete():
    """a251a82 / c8fcd21. Every required suffix is checked for two archive layouts."""
    release = runpy.run_path(str(ROOT / "scripts" / "release_checks.py"))
    check = release["_missing_release_doc_members"]
    required = release["REQUIRED_RELEASE_DOC_MEMBER_SUFFIXES"]
    version = release["_read_declared_version"](ROOT / "pyproject.toml")
    for missing in required:
        for prefix in (f"memdsl-{version}/", "memdsl.data/data/share/doc/memdsl/"):
            entries = [(prefix + name, b"") for name in sorted(required - {missing})]
            assert check(entries) == [missing]
            assert check([(prefix + missing, b""), *entries]) == []


@pytest.mark.parametrize("declared,runtime,expected", list(product(("1.2.3", "1.2.4"), repeat=3)))
def test_release_version_check_rejects_every_disagreement(tmp_path, declared, runtime, expected):
    """83c9f1d / 519e0ce. Self-consistency and the requested release version are independent."""
    release = runpy.run_path(str(ROOT / "scripts" / "release_checks.py"))
    package = tmp_path / "src" / "memdsl"
    package.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(f'version = "{declared}"\n', encoding="utf-8")
    (package / "__init__.py").write_text(f'__version__ = "{runtime}"\n', encoding="utf-8")
    if declared == runtime == expected:
        assert release["check_version"](tmp_path, expected) is None
    else:
        with pytest.raises(AssertionError):
            release["check_version"](tmp_path, expected)


def test_ci_expected_package_version_matches_project():
    """83c9f1d. Check both the old inline CI assertion and today's CI version setting."""
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    expected = re.findall(
        r'''(?:MEMDSL_RELEASE_VERSION:\s*|memdsl\.__version__\s*==\s*)["']([0-9.]+)["']''',
        workflow,
    )
    assert set(expected) == {metadata["project"]["version"]}
