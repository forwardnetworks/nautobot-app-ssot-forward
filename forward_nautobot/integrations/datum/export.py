"""The one code path behind both the manual command and the sync job."""

from __future__ import annotations

import os

from .adapters import BundleTarget, NautobotExportSource
from .bundle import write_bundle

BUNDLE_NAME = "inventory-export.json"


def export_bundle(path: str, *, dry_run: bool = False, source=None, target=None) -> dict:
    """Diff the source against the bundle at ``path`` and (unless dry-run) rewrite it.

    ``source``/``target`` are injectable for tests. Returns the diff summary.
    """
    source = source if source is not None else NautobotExportSource()
    target = target if target is not None else BundleTarget(path=path)
    source.load()
    target.load()
    diff = source.diff_to(target)
    summary = dict(diff.summary())
    if not dry_run:
        source.sync_to(target)
        write_bundle(path, target.to_bundle())
    summary["written"] = not dry_run
    summary["path"] = path
    return summary


def bundle_path(directory: str) -> str:
    return os.path.join(directory, BUNDLE_NAME)
