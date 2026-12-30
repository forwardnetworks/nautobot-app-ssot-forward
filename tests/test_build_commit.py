"""The wheel says which commit it was built from."""

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
BUILD_FILE = "forward_nautobot/_build.json"


def _build(tmp_path: Path, commit: str | None):
    tree = tmp_path / "tree"
    ignore = shutil.ignore_patterns("__pycache__", "_build.json")
    shutil.copytree(ROOT / "forward_nautobot", tree / "forward_nautobot", ignore=ignore)
    for name in ("pyproject.toml", "build_backend.py", "README.md", ".gitignore"):
        shutil.copy(ROOT / name, tree / name)
    env = {key: value for key, value in os.environ.items() if key != "SOURCE_COMMIT"}
    if commit is not None:
        env["SOURCE_COMMIT"] = commit
    command = [sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir"]
    run = subprocess.run(
        [*command, str(tmp_path / "out"), "."], cwd=tree, env=env, capture_output=True, text=True
    )
    return run, tree


def _commit_in_wheel(tmp_path: Path):
    (wheel,) = (tmp_path / "out").glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        if BUILD_FILE not in archive.namelist():
            return None
        return json.loads(archive.read(BUILD_FILE))["commit"]


def test_wheel_carries_the_commit_and_leaves_the_tree_clean(tmp_path):
    run, tree = _build(tmp_path, COMMIT)
    assert run.returncode == 0, run.stderr
    assert _commit_in_wheel(tmp_path) == COMMIT
    assert not (tree / BUILD_FILE).exists()


def test_wheel_without_a_commit_has_no_build_file(tmp_path):
    run, _tree = _build(tmp_path, None)
    assert run.returncode == 0, run.stderr
    assert _commit_in_wheel(tmp_path) is None


def test_a_commit_that_is_not_40_hex_stops_the_build(tmp_path):
    run, _tree = _build(tmp_path, "main")
    assert run.returncode != 0
    assert not list((tmp_path / "out").glob("*.whl"))
