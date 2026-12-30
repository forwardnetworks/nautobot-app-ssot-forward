#!/usr/bin/env python3
from __future__ import annotations

import argparse
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

REPO_ROOT = Path(__file__).resolve().parents[1]
# Read from the source tree, never imported: the release job runs this script while the
# registry push credential is mounted, so it must not execute package code.
QUERY_DIR = REPO_ROOT / "forward_nautobot" / "integrations" / "forward" / "queries"
QUERY_FILENAMES: tuple[str, ...] = tuple(sorted(path.name for path in QUERY_DIR.glob("*.nqe")))

EXPECTED_FILES = (
    "forward_nautobot/forms.py",
    "forward_nautobot/models.py",
    "forward_nautobot/views.py",
    "forward_nautobot/template_content.py",
    "forward_nautobot/templates/forward_nautobot/base.html",
    "forward_nautobot/templates/forward_nautobot/home.html",
    "forward_nautobot/templates/forward_nautobot/status.html",
    "forward_nautobot/templates/forward_nautobot/diagnostics.html",
    "forward_nautobot/templates/forward_nautobot/slice_detail.html",
    "forward_nautobot/templates/forward_nautobot/configuration.html",
    "forward_nautobot/templates/forward_nautobot/inc/verdict.html",
    "forward_nautobot/templates/forward_nautobot/inc/summary.html",
    "forward_nautobot/templates/forward_nautobot/inc/profiles.html",
    "forward_nautobot/templates/forward_nautobot/inc/slices.html",
    "forward_nautobot/templates/forward_nautobot/inc/rows.html",
    "forward_nautobot/templates/forward_nautobot/inc/sync_panel.html",
    "forward_nautobot/migrations/__init__.py",
    "forward_nautobot/migrations/0001_initial.py",
    "forward_nautobot/migrations/0002_forwardconnectionprofile_last_snapshot_id.py",
    "forward_nautobot/migrations/0003_forwardconnectionprofile_last_query_reference.py",
    "forward_nautobot/migrations/0004_forwardconnectionprofile_last_query_mode.py",
    "forward_nautobot/migrations/0005_forwardconnectionprofile_verify_tls.py",
    "forward_nautobot/migrations/0006_forwardconnectionprofile_last_support_bundle_json.py",
    "forward_nautobot/migrations/0007_device_scope_filters.py",
    "forward_nautobot/migrations/0008_cloud_scope.py",
    "forward_nautobot/integrations/forward/contrib_sync.py",
    "forward_nautobot/integrations/forward/managed.py",
    "forward_nautobot/integrations/forward/dry_run.py",
    "forward_nautobot/integrations/forward/explain.py",
    "forward_nautobot/integrations/forward/health.py",
    "forward_nautobot/composition_root.py",
    "forward_nautobot/integrations/forward/profile.py",
    "forward_nautobot/integrations/forward/sync.py",
    "forward_nautobot/integrations/forward/sync_policies.py",
    "forward_nautobot/integrations/forward/reporting.py",
    "forward_nautobot/integrations/forward/ports/__init__.py",
    "forward_nautobot/integrations/forward/ports/forward_api.py",
    "forward_nautobot/integrations/forward/ports/profile.py",
    "forward_nautobot/integrations/forward/ports/sync.py",
    "forward_nautobot/integrations/datum/ports.py",
    "forward_nautobot/integrations/datum/__init__.py",
    "forward_nautobot/integrations/datum/adapters.py",
    "forward_nautobot/integrations/datum/bundle.py",
    "forward_nautobot/integrations/datum/export.py",
    "forward_nautobot/integrations/datum/flag.py",
    "forward_nautobot/integrations/datum/jobs.py",
    "forward_nautobot/integrations/forward/architecture_audit.py",
    "forward_nautobot/integrations/forward/drift.py",
    "forward_nautobot/integrations/forward/override_history.py",
    "forward_nautobot/migrations/0009_forwarddeleteoverride.py",
    "forward_nautobot/management/commands/forward_delete_overrides.py",
    "forward_nautobot/integrations/forward/query_publishing.py",
    "forward_nautobot/integrations/forward/write_path.py",
    "forward_nautobot/management/commands/forward_dry_run.py",
    "forward_nautobot/management/commands/forward_publish_queries.py",
    "forward_nautobot/management/commands/forward_health.py",
    "forward_nautobot/management/commands/datum_export.py",
    "forward_nautobot/management/commands/forward_architecture_audit.py",
    "forward_nautobot/integrations/forward/queries/README.md",
) + tuple(f"forward_nautobot/integrations/forward/queries/{name}" for name in QUERY_FILENAMES)


def _package_version() -> str:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(pyproject["tool"]["poetry"]["version"]).strip()


def _resolve_wheel_path(value: str | None, *, version: str) -> Path:
    if value:
        return Path(value)
    dist_dir = Path("dist")
    wheels = sorted(
        dist_dir.glob(f"nautobot_app_ssot_forward-{version}-*.whl"),
        key=lambda path: path.stat().st_mtime,
    )
    if not wheels:
        raise FileNotFoundError(f"No nautobot-app-ssot-forward {version} wheel found in dist/.")
    return wheels[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check bundled wheel contents.")
    parser.add_argument("--wheel-path", default="", help="Path to a built wheel.")
    args = parser.parse_args(argv)

    version = _package_version()
    wheel_path = _resolve_wheel_path(args.wheel_path or None, version=version)
    with ZipFile(wheel_path) as wheel:
        names = set(wheel.namelist())
        metadata_names = sorted(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = (
            BytesParser().parsebytes(wheel.read(metadata_names[0])) if metadata_names else None
        )

    failures = [
        f"missing wheel file: {expected}" for expected in EXPECTED_FILES if expected not in names
    ]
    if metadata is None:
        failures.append("missing wheel distribution METADATA")
    elif metadata.get("Version") != version:
        failures.append(
            f"wheel metadata version {metadata.get('Version')!r} does not match {version!r}"
        )

    if failures:
        print(f"Wheel contents check failed for {wheel_path}:")
        for failure in failures:
            print(f"- {failure}")
        return 1

    print(f"Wheel contents check passed for {wheel_path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
