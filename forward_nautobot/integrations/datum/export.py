"""The one code path behind both the manual command and the sync job."""

from __future__ import annotations

import os

from .ports import ExportSource, ExportTarget

_BUNDLE_NAME = "inventory-export.json"


def export_bundle(
    path: str, *, source: ExportSource, target: ExportTarget, dry_run: bool = False
) -> dict:
    """Diff the source against the bundle target and (unless dry-run) rewrite it at ``path``.

    Returns the diff summary.
    """
    source.load()
    target.load()
    diff = source.diff_to(target)
    summary = dict(diff.summary())
    if not dry_run:
        source.sync_to(target)
        target.write(path)
    summary["written"] = not dry_run
    summary["path"] = path
    return summary


def bundle_path(directory: str) -> str:
    return os.path.join(directory, _BUNDLE_NAME)
