"""0.11.0 release metadata and inherited release-gate assertions."""

from pathlib import Path
import hashlib
import importlib.util
import io
import zipfile
import json
import re
import subprocess

import memdsl
import pytest


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_VERSION = "0.11.0"
EXPECTED_RELEASE_DATE = "2026-12-22"
PUBLISHED_RECEIPT_VERSION = "0.9.0"
EXPECTED_HATCHLING = "1.31.0"
PY39_HATCHLING = "1.27.0"


def test_registry_and_mcpb_metadata_are_consistent_and_read_only() -> None:
    registry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    manifest = json.loads(
        (ROOT / "mcpb" / "manifest.json").read_text(encoding="utf-8")
    )
    assert registry["name"] == "io.github.Liyuan1992/memdsl"
    assert registry["version"] == EXPECTED_VERSION
    assert manifest["version"] == EXPECTED_VERSION
    package = registry["packages"][0]
    assert package["registryType"] == "mcpb"
    assert package["version"] == EXPECTED_VERSION
    assert package["identifier"] == (
        "https://github.com/Liyuan1992/memdsl/releases/download/"
        f"v{EXPECTED_VERSION}/memdsl-{EXPECTED_VERSION}.mcpb"
    )
    bundle_project = (ROOT / "mcpb" / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{EXPECTED_VERSION}"' in bundle_project.splitlines()
    assert f'"memdsl[mcp]=={EXPECTED_VERSION}"' in bundle_project
    assert re.fullmatch(r"[0-9a-f]{64}", package["fileSha256"])
    args = manifest["server"]["mcp_config"]["args"]
    scopes = args[args.index("--scopes") + 1].split(",")
    assert scopes == ["read:summary", "read:search"]
    from memdsl.mcp_server import READ_ONLY_TOOLS
    assert "--read-only" in args and [t["name"] for t in manifest["tools"]] == list(READ_ONLY_TOOLS)
    assert all(not scope.startswith("write:") for scope in scopes)
    assert (ROOT / "mcpb" / "src" / "server.py").is_file()


def test_portable_installer_is_exact_reproducible_and_pinned(tmp_path) -> None:
    script = ROOT / "scripts" / "release_checks.py"
    spec = importlib.util.spec_from_file_location("release_bundle", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    destination = tmp_path / "release.mcpb"
    module.build_mcpb(ROOT, destination)
    data = destination.read_bytes()
    assert module.mcpb_bytes(ROOT) == data
    metadata = json.loads((ROOT / "server.json").read_text(encoding="utf8"))
    assert hashlib.sha256(data).hexdigest() == metadata["packages"][0]["fileSha256"]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == ["manifest.json", "pyproject.toml", "src/server.py"]
        for name in archive.namelist():
            assert archive.read(name) == (ROOT / "mcpb" / name).read_bytes()
    with pytest.raises(FileExistsError):
        module.build_mcpb(ROOT, destination)


def test_release_version_is_consistent_across_runtime_and_project_metadata() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"\s*$', pyproject, re.MULTILINE)
    assert match is not None
    assert match.group(1) == EXPECTED_VERSION
    assert memdsl.__version__ == EXPECTED_VERSION
    assert f"## {EXPECTED_VERSION} - {EXPECTED_RELEASE_DATE}" in (
        ROOT / "CHANGELOG.md"
    ).read_text(encoding="utf-8")
    citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    assert f'version: "{EXPECTED_VERSION}"' in citation
    assert f"date-released: {EXPECTED_RELEASE_DATE}" in citation


def test_release_source_bytes_and_build_backend_are_canonical() -> None:
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "* text=auto eol=lf" in attributes
    assert "*.bat text eol=crlf" in attributes
    assert "*.cmd text eol=crlf" in attributes

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".cff-venv/" in gitignore

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    py39 = f"hatchling=={PY39_HATCHLING}; python_version < '3.10'"
    release = f"hatchling=={EXPECTED_HATCHLING}; python_version >= '3.10'"
    assert pyproject.count(f'"{py39}"') == 2
    assert pyproject.count(f'"{release}"') == 2
    assert '"/.cff-venv"' in pyproject
    assert f'"/docs/releases/{PUBLISHED_RECEIPT_VERSION}.md"' in pyproject


def test_ci_covers_core_mcp_security_and_artifact_release_gates() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert f'MEMDSL_RELEASE_VERSION: "{EXPECTED_VERSION}"' in workflow
    assert 'SOURCE_DATE_EPOCH: "1784077269"' in workflow
    for version in ("3.9", "3.10", "3.11", "3.12", "3.13"):
        assert f'"{version}"' in workflow
    assert 'python-version: ["3.9", "3.10", "3.11", "3.12", "3.13"]' in workflow
    assert 'python-version: ["3.10", "3.13"]' in workflow
    assert workflow.count("fetch-depth: 0") == 3
    assert '.[dev,mcp]' in workflow
    assert "test_phase_three_indexed_query_trace.py" in workflow
    assert "test_phase_four_use_dialect.py" in workflow
    assert "test_phase_five_quarantine_enforcement.py" in workflow
    assert "test_phase_six_explicit_edges.py" in workflow
    assert "release_checks.py release-docs" in workflow
    assert "release_checks.py source-date-epoch" in workflow
    assert "release_checks.py source-tree" in workflow
    assert "release_checks.py build-toolchain" in workflow
    assert "python -m build --no-isolation" in workflow
    assert "RUNNER_TEMP" in workflow
    assert "cffconvert" in workflow
    assert "--validate" in workflow
    assert "python -m venv .cff-venv" not in workflow
    assert "release_checks.py artifacts" in workflow
    assert "release_fresh_install.py" in workflow


def test_supported_python_classifiers_match_the_core_ci_matrix() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    # The first matrix in the workflow is the core interpreter matrix.
    match = re.search(r"python-version: \[([^\]]+)\]", workflow)
    assert match is not None
    versions = re.findall(r'"([^"]+)"', match.group(1))
    assert versions == ["3.9", "3.10", "3.11", "3.12", "3.13"]
    for version in versions:
        assert f'"Programming Language :: Python :: {version}"' in pyproject


def test_publish_workflow_runs_complete_gates_before_upload() -> None:
    workflow = (ROOT / ".github" / "workflows" / "publish.yml").read_text(
        encoding="utf-8"
    )
    assert 'SOURCE_DATE_EPOCH: "1784077269"' in workflow
    assert "fetch-depth: 0" in workflow
    assert "test_phase_six_explicit_edges.py" in workflow
    publish_index = workflow.index("pypa/gh-action-pypi-publish")
    required = [
        '.[dev,mcp]',
        "release_checks.py version",
        "release_checks.py source-date-epoch",
        "release_checks.py source-tree",
        "release_checks.py build-toolchain",
        "release_checks.py release-docs",
        "RUNNER_TEMP",
        "cffconvert",
        "--validate",
        "python -m compileall",
        "python -m pytest -q",
        "python -m build --no-isolation",
        "python -m twine check",
        "release_checks.py artifacts",
        "release_fresh_install.py",
    ]
    for command in required:
        assert command in workflow
        assert workflow.index(command) < publish_index
    assert "python -m venv .cff-venv" not in workflow


def test_artifact_member_privacy_rules_reject_runtime_and_private_inputs() -> None:
    script = ROOT / "scripts" / "release_checks.py"
    spec = importlib.util.spec_from_file_location("release_checks", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    prefix = f"memdsl-{EXPECTED_VERSION}"
    assert module._check_member_name(f"{prefix}/examples/alex/self.mem") == []
    assert module._check_member_name(
        f"{prefix}/tests/fixtures/phase_minus_one/baseline.mem"
    ) == []
    synthetic_entries = [
        (f"{prefix}/{suffix}", b"")
        for suffix in module.REQUIRED_RELEASE_DOC_MEMBER_SUFFIXES
    ]
    assert module._missing_release_doc_members(synthetic_entries) == []
    assert module._missing_release_doc_members(synthetic_entries[:-1])
    for forbidden in (
        f"{prefix}/AGENTS.md",
        f"{prefix}/approved.mem",
        f"{prefix}/private/workspace.mem",
        f"{prefix}/.memdsl/audit.log",
        f"{prefix}/docs/launch_article_zh.md",
        f"{prefix}/.env.production",
        f"{prefix}/cache.sqlite3",
        f"{prefix}/private-review.xlsx",
        f"{prefix}/id_ed25519",
    ):
        assert module._check_member_name(forbidden), forbidden


def test_release_documentation_and_frozen_evidence_contract() -> None:
    script = ROOT / "scripts" / "release_checks.py"
    spec = importlib.util.spec_from_file_location("release_checks_docs", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.check_release_docs(ROOT)


def test_historical_baseline_rejects_a_newer_runtime() -> None:
    script = ROOT / "benchmarks" / "phase_minus_one_baseline.py"
    spec = importlib.util.spec_from_file_location("phase_minus_one_baseline", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.__version__ == EXPECTED_VERSION
    lf_digest = module.canonical_source_digest(
        [("memdsl/example.py", b"value = 1\n")]
    )
    crlf_digest = module.canonical_source_digest(
        [("memdsl/example.py", b"value = 1\r\n")]
    )
    assert lf_digest == crlf_digest

    if not (ROOT / ".git").exists():
        pytest.skip("Git history is required to verify the historical source anchor")

    runtime_diff = subprocess.run(
        [
            "git",
            "diff",
            "--quiet",
            module.BASELINE_SOURCE_COMMIT,
            module.BASELINE_CHARACTERIZATION_COMMIT,
            "--",
            "src/memdsl",
        ],
        cwd=ROOT,
        check=False,
    )
    assert runtime_diff.returncode == 0

    names = subprocess.check_output(
        [
            "git",
            "ls-tree",
            "-r",
            "--name-only",
            module.BASELINE_CHARACTERIZATION_COMMIT,
            "--",
            "src/memdsl",
        ],
        cwd=ROOT,
        text=True,
    ).splitlines()
    source_files = [
        (
            Path(name).relative_to("src").as_posix(),
            subprocess.check_output(
                [
                    "git",
                    "show",
                    f"{module.BASELINE_CHARACTERIZATION_COMMIT}:{name}",
                ],
                cwd=ROOT,
            ),
        )
        for name in names
        if name.endswith(".py")
    ]
    anchored_digest = module.canonical_source_digest(source_files)
    assert anchored_digest == module.EXPECTED_RUNTIME_SOURCE_SHA256
    module.validate_runtime_identity(
        module.EXPECTED_MEMDSL_VERSION,
        anchored_digest,
    )
    with pytest.raises(RuntimeError, match="requires the runtime source anchored"):
        module.require_baseline_runtime()
