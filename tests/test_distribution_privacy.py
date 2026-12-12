"""Runtime files never enter a source distribution, including outside Git."""

import shutil
from pathlib import Path

from hatchling.builders.sdist import SdistBuilder


def test_source_distribution_excludes_unignored_runtime_files(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shutil.copyfile(root / "pyproject.toml", tmp_path / "pyproject.toml")
    (tmp_path / "README.md").write_text("Synthetic package fixture.\n", encoding="utf-8")
    public = ["src/memdsl/__init__.py", "tests/test_example.py", "examples/demo/memory.mem"]
    private = [
        "docs/local/unpublished-working-notes.md",
        "data/ai_coding_feedback/events.jsonl",
        "data/private/profile.json",
        "logs/session.jsonl",
        "tmp/report.json",
        ".env",
        "local-config.json",
        "approved.mem",
        ".memdsl/proposals/example.mem.proposal",
    ]
    for name in public + private:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture\n", encoding="utf-8")
    # No .gitignore and no repository: the packaging boundary must stand alone.
    selected = {
        Path(item.relative_path).as_posix()
        for item in SdistBuilder(str(tmp_path)).recurse_included_files()
    }
    assert set(public) <= selected
    assert not set(private) & selected
