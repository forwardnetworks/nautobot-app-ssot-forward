"""The sdist uploaded beside the wheel holds only the package and packaging metadata."""

from __future__ import annotations

import importlib.util
import io
import tarfile
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_sdist_contents.py"
_spec = importlib.util.spec_from_file_location("check_sdist_contents", _SCRIPT)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

ROOT = "nautobot_app_ssot_forward-1.2.3"
GOOD = (
    "PKG-INFO",
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "forward_nautobot/__init__.py",
    "forward_nautobot/integrations/forward/queries/forward_devices.nqe",
)


def _sdist(tmp_path: Path, files, *, root: str = ROOT, symlink: str = "") -> Path:
    path = tmp_path / f"{root}.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name in files:
            data = b"x"
            # "other-root/..." stands for a member outside the sdist's single root.
            member = name if name.startswith("other-root/") else f"{root}/{name}"
            info = tarfile.TarInfo(member)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if symlink:
            info = tarfile.TarInfo(f"{root}/{symlink}")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return path


def test_package_and_metadata_only_passes(tmp_path):
    assert check.sdist_problems(_sdist(tmp_path, GOOD)) == []


def test_a_file_outside_the_package_fails(tmp_path):
    problems = check.sdist_problems(_sdist(tmp_path, (*GOOD, "tests/test_x.py", ".github/x.yml")))
    assert "unexpected file: tests/test_x.py" in problems
    assert "unexpected file: .github/x.yml" in problems


def test_a_second_root_fails(tmp_path):
    problems = check.sdist_problems(_sdist(tmp_path, (*GOOD, "other-root/file")))
    assert problems and "one root directory" in problems[0]


def test_a_symlink_fails(tmp_path):
    problems = check.sdist_problems(_sdist(tmp_path, GOOD, symlink="forward_nautobot/link"))
    assert any("not a regular file" in p for p in problems)


def test_missing_package_init_fails(tmp_path):
    files = tuple(f for f in GOOD if f != "forward_nautobot/__init__.py")
    assert "missing: forward_nautobot/__init__.py" in check.sdist_problems(_sdist(tmp_path, files))


def test_main_needs_exactly_one_sdist(tmp_path):
    assert check.main(["--dist-dir", str(tmp_path)]) == 1
    _sdist(tmp_path, GOOD)
    assert check.main(["--dist-dir", str(tmp_path)]) == 0
