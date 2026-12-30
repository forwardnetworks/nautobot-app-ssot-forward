#!/usr/bin/env python3
"""Check that the built sdist holds only the package and its packaging metadata.

The wheel has its own check (check_wheel_contents.py); the sdist is uploaded
beside it, so it must not carry anything else from the tree: no tests, docs,
CI files, decision records or local state. Every member must sit under the one
``<name>-<version>/`` root, be a regular file or directory, and be either inside
``forward_nautobot/`` or one of the allowed top-level files.
"""

from __future__ import annotations

import argparse
import sys
import tarfile
from pathlib import Path

ALLOWED_TOP_LEVEL_FILES = frozenset(
    {"PKG-INFO", "pyproject.toml", "build_backend.py", "README.md", "LICENSE"}
)
PACKAGE_DIR = "forward_nautobot"
REQUIRED = ("PKG-INFO", "pyproject.toml", f"{PACKAGE_DIR}/__init__.py")


def sdist_problems(path: Path) -> list[str]:
    problems: list[str] = []
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
    if not members:
        return [f"{path.name}: empty archive"]
    roots = {member.name.split("/", 1)[0] for member in members}
    if len(roots) != 1:
        return [f"{path.name}: expected one root directory, found {sorted(roots)}"]
    root = roots.pop()
    seen: set[str] = set()
    for member in members:
        name = member.name
        if name.startswith("/") or ".." in Path(name).parts:
            problems.append(f"unsafe path: {name}")
            continue
        if not (member.isfile() or member.isdir()):
            problems.append(f"not a regular file or directory: {name}")
            continue
        relative = name[len(root) :].lstrip("/")
        if not relative or member.isdir():
            continue
        seen.add(relative)
        if relative.startswith(f"{PACKAGE_DIR}/"):
            continue
        if relative in ALLOWED_TOP_LEVEL_FILES:
            continue
        problems.append(f"unexpected file: {relative}")
    for required in REQUIRED:
        if required not in seen:
            problems.append(f"missing: {required}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the built sdist's contents.")
    parser.add_argument("--dist-dir", default="dist", help="Directory holding the built sdist.")
    args = parser.parse_args(argv)
    sdists = sorted(Path(args.dist_dir).glob("*.tar.gz"))
    if len(sdists) != 1:
        print(
            f"expected exactly one sdist in {args.dist_dir}, found {len(sdists)}", file=sys.stderr
        )
        return 1
    problems = sdist_problems(sdists[0])
    for problem in problems:
        print(f"{sdists[0].name}: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"Sdist contents check passed: {sdists[0].name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
