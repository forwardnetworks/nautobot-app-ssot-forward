"""Composition root: the one module that constructs adapters (ARCHITECTURE.md, Ports and Adapters).

Use cases receive what they need as ports; primary adapters (jobs, views, the API and the
management commands) come here for the adapters behind those ports. Nothing else imports this
module. Optional or heavy adapters are imported inside their factories, so the main job loads
without them and a feature that is flagged off is never imported.

Never import a job module, ``navigation`` or the package ``__init__`` from here: those would
cycle back, or load before Django's app registry is ready.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .fixture_support import fixture_coverage, fixture_path, fixture_payload, seed_profile
from .integrations.datum.flag import SETTING as DATUM_EXPORT_SETTING
from .integrations.datum.flag import datum_export_dir, datum_export_enabled
from .integrations.forward.client import ForwardClient
from .integrations.forward.managed import is_managed
from .models import (
    ForwardConnectionProfile,
    ForwardDeleteOverride,
    profile_records,
    save_profile_record,
    save_profile_record_for_user,
    save_run_history,
)

__all__ = [
    "is_managed",
    "DATUM_EXPORT_SETTING",
    "datum_export_dir",
    "datum_export_enabled",
    "datum_source",
    "datum_target",
    "default_sync_deps",
    "export_datum_bundle",
    "fixture_coverage",
    "fixture_path",
    "fixture_payload",
    "profile_records",
    "record_delete_overrides",
    "ForwardClient",
    "ForwardConnectionProfile",
    "ForwardDeleteOverride",
    "contrib_include_cables",
    "contrib_include_cloud",
    "contrib_writer",
    "run_fixture_dry_run",
    "save_profile_record",
    "save_profile_record_for_user",
    "save_run_history",
    "seed_profile",
    "sync_adapters",
    "sync_policies",
]


def sync_policies():
    """The domain behaviour the sync adapters apply (``SyncPolicies``), injected here."""
    from .integrations.forward.sync_policies import DomainSyncPolicies

    return DomainSyncPolicies()


class _DiffSyncAdapters:
    """``SyncAdapters`` over the DiffSync source and target adapters."""

    def source(self, *, model_names, use_defaults: bool = True):
        from .integrations.forward.adapters import ForwardSourceAdapter

        return ForwardSourceAdapter(
            model_names=model_names, use_defaults=use_defaults, policies=sync_policies()
        )

    def target(self, *, model_names, use_defaults: bool = True):
        from .integrations.forward.adapters import NautobotTargetAdapter

        return NautobotTargetAdapter(
            model_names=model_names, use_defaults=use_defaults, policies=sync_policies()
        )


def sync_adapters() -> _DiffSyncAdapters:
    return _DiffSyncAdapters()


def run_fixture_dry_run(
    fixture_path: str | Path,
    *,
    model_names: tuple[str, ...] | list[str] | None = None,
    sample_size: int = 3,
    sharing_profile: str = "external",
) -> Any:
    """Replay a fixture file: read it here (an adapter's job), plan it in the use case."""
    from .fixture_support import load_fixture_payload
    from .integrations.forward.dry_run import plan_fixture_dry_run

    return plan_fixture_dry_run(
        load_fixture_payload(fixture_path),
        adapters=sync_adapters(),
        fixture_path=fixture_path,
        model_names=model_names,
        sample_size=sample_size,
        sharing_profile=sharing_profile,
    )


def datum_source(*, job: Any = None, sync: Any = None):
    """The Nautobot inventory source for the datum export (imports DiffSync on first use)."""
    from .integrations.datum.adapters import NautobotExportSource

    return NautobotExportSource(job=job, sync=sync)


def datum_target(path: str, *, job: Any = None, sync: Any = None):
    """The bundle file target for the datum export."""
    from .integrations.datum.adapters import BundleTarget

    return BundleTarget(path=path, job=job, sync=sync)


def export_datum_bundle(path: str, *, dry_run: bool = False, source=None, target=None) -> dict:
    """The datum export with its default Nautobot source and bundle file target."""
    from .integrations.datum.export import export_bundle

    return export_bundle(
        path,
        source=source if source is not None else datum_source(),
        target=target if target is not None else datum_target(path),
        dry_run=dry_run,
    )


class _ContribWriter:
    """``ContribWriter`` over the contrib_sync module, looked up at call time so patches land."""

    def run_contrib_full_sync(self, **kwargs: Any) -> dict[str, Any]:
        from .integrations.forward import contrib_sync

        kwargs.setdefault("policies", sync_policies())
        return contrib_sync.run_contrib_full_sync(**kwargs)

    def run_contrib_cloud_sync(self, **kwargs: Any) -> dict[str, Any]:
        from .integrations.forward import contrib_sync

        kwargs.setdefault("policies", sync_policies())
        return contrib_sync.run_contrib_cloud_sync(**kwargs)


def contrib_writer() -> _ContribWriter:
    return _ContribWriter()


def record_delete_overrides(**kwargs: Any) -> None:
    """Persist applied delete overrides (the ORM adapter imports its models at call time)."""
    from .integrations.forward.override_history import record_delete_overrides as _record

    _record(**kwargs)


def _plugin_setting(name: str, default: bool) -> bool:
    try:
        from django.conf import settings

        return bool((settings.PLUGINS_CONFIG or {}).get("forward_nautobot", {}).get(name, default))
    except Exception:
        return default


def contrib_include_cloud() -> bool:
    """Whether the contrib path also syncs cloud accounts, networks and services.

    On by default; disable with
    ``PLUGINS_CONFIG = {"forward_nautobot": {"contrib_include_cloud": False}}``.
    """
    return _plugin_setting("contrib_include_cloud", True)


def contrib_include_cables() -> bool:
    """Whether the contrib path also imports inferred interface cables (topology).

    On by default; disable with
    ``PLUGINS_CONFIG = {"forward_nautobot": {"contrib_include_cables": False}}``.
    """
    return _plugin_setting("contrib_include_cables", True)


def default_sync_deps():
    """``SyncDeps`` wired to the real adapters, for entry points other than the SSoT job."""
    from .integrations.forward.cloud import ForwardCloudIngestionPlanner
    from .integrations.forward.planner import ForwardIngestionPlanner
    from .integrations.forward.ports.sync import SyncDeps
    from .integrations.forward.sync import record_applied_overrides

    return SyncDeps(
        forward_client=ForwardClient,
        ingestion_planner=lambda client: ForwardIngestionPlanner(client, adapters=sync_adapters()),
        cloud_planner=ForwardCloudIngestionPlanner,
        contrib=contrib_writer(),
        save_profile=lambda record: save_run_history(
            record, manager=getattr(ForwardConnectionProfile, "objects", None)
        ),
        record_overrides=lambda profile, plan, write_execution: record_applied_overrides(
            profile, plan, write_execution, recorder=record_delete_overrides
        ),
        include_cloud=contrib_include_cloud,
        include_cables=contrib_include_cables,
    )
