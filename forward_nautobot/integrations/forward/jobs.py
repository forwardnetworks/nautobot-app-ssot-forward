"""Job helpers for the Forward integration."""

from __future__ import annotations

import re
from collections import namedtuple
from datetime import datetime
from types import SimpleNamespace

from ...composition_root import (
    ForwardClient,
    ForwardConnectionProfile,
    contrib_include_cables,
    contrib_include_cloud,
    contrib_writer,
    profile_records,
    record_delete_overrides,
    save_run_history,
    sync_adapters,
    sync_policies,
)
from .cloud import ForwardCloudIngestionPlanner
from .planner import ForwardIngestionPlanner
from .ports.forward_api import LATEST_PROCESSED_SNAPSHOT
from .ports.profile import ForwardConnectionProfileRecord
from .ports.sync import CORE_MODEL_MAPPINGS, IngestionOptions, SyncDeps
from .sync import (
    build_connection_settings,
    build_ingestion_request,
    coerce_bool,
    record_applied_overrides,
    resolve_profile_record,
    run_ingestion,
)

try:
    from django.apps import apps as django_apps
except ModuleNotFoundError:  # pragma: no cover - local compatibility import path
    django_apps = None

try:
    from nautobot.apps.jobs import BooleanVar, ChoiceVar, IntegerVar, StringVar, register_jobs
except Exception:  # pragma: no cover - local compatibility import path

    class _Var:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    class BooleanVar(_Var):
        pass

    class ChoiceVar(_Var):
        pass

    class IntegerVar(_Var):
        pass

    class StringVar(_Var):
        pass

    def register_jobs(*jobs):  # type: ignore[no-redef]
        return None


try:
    from nautobot_ssot.jobs.base import DataMapping, DataSource
except Exception:  # pragma: no cover - local compatibility import path
    DataMapping = namedtuple(
        "DataMapping",
        ["source_name", "source_url", "target_name", "target_url"],
    )

    class DataSource:  # type: ignore[too-many-ancestors]
        """Fallback SSoT base for local tests without nautobot-ssot installed."""

        logger = None
        job_result = None

        def __init__(self):
            self.dryrun = True
            self.memory_profiling = False
            self.parallel_loading = False
            self.sync = None
            self.source_adapter = None
            self.target_adapter = None

        def run(self, *args, **kwargs):
            self.dryrun = bool(kwargs.get("dryrun", True))
            self.memory_profiling = bool(kwargs.get("memory_profiling", False))
            self.parallel_loading = bool(kwargs.get("parallel_loading", False))
            self.sync = SimpleNamespace(
                source=getattr(self.__class__, "data_source", "Forward Networks"),
                target=getattr(self.__class__, "data_target", "Nautobot"),
                dry_run=self.dryrun,
                job_result=self.job_result,
                start_time=datetime.now(),
                diff={},
                summary={},
                save=lambda *args, **kwargs: None,
            )
            return self.sync_data(self.memory_profiling)


def _split_unique_id(unique_id: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in str(unique_id or "").split("|") if part.strip())


def _normalized_lookup_key(model_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(model_name or "").split(".", 1)[-1].lower())


LOOKUP_ALIASES: dict[str, tuple[str, str] | str] = {
    "devicetype": "_lookup_device_type",
    "locationtype": ("dcim", "LocationType"),
    "role": ("extras", "Role"),
    "status": ("extras", "Status"),
    "manufacturer": ("dcim", "Manufacturer"),
    "platform": ("dcim", "Platform"),
    "moduletype": "_lookup_module_type",
}


def _iter_persisted_profile_records() -> tuple[ForwardConnectionProfileRecord, ...]:
    return profile_records(getattr(ForwardConnectionProfile, "objects", None))


def _resolve_profile_record(**data):
    return resolve_profile_record(data, profiles=_iter_persisted_profile_records())


def _save_profile_record(
    record: ForwardConnectionProfileRecord,
    *,
    manager=None,
) -> ForwardConnectionProfileRecord | None:
    return save_run_history(
        record, manager=manager or getattr(ForwardConnectionProfile, "objects", None)
    )


def _build_connection_settings(**data):
    return build_connection_settings(data)


def _build_ingestion_request(*, dryrun: bool, **data):
    # The ORM read stays here, where tests patch ``ForwardConnectionProfile``; the parsing is
    # the sync use case's.
    return build_ingestion_request(data, dryrun=dryrun, profiles=_iter_persisted_profile_records())


def _record_applied_overrides(profile, plan, write_execution) -> None:
    record_applied_overrides(profile, plan, write_execution, recorder=record_delete_overrides)


def _sync_deps() -> SyncDeps:
    """The sync use case's collaborators, read from this module at call time.

    Reading the module globals here (not at import) keeps every test patch of
    ``jobs.ForwardClient``, ``jobs.ForwardIngestionPlanner``,
    ``jobs.ForwardCloudIngestionPlanner`` and ``jobs._save_profile_record`` effective.
    """
    return SyncDeps(
        forward_client=ForwardClient,
        ingestion_planner=lambda client: ForwardIngestionPlanner(client, adapters=sync_adapters()),
        cloud_planner=ForwardCloudIngestionPlanner,
        contrib=contrib_writer(),
        save_profile=_save_profile_record,
        record_overrides=_record_applied_overrides,
        include_cloud=contrib_include_cloud,
        include_cables=contrib_include_cables,
    )


def _ingestion_options(data) -> IngestionOptions:
    return IngestionOptions(
        publish_queries=coerce_bool(data.get("publish_queries")),
        overwrite_queries=coerce_bool(data.get("overwrite_queries")),
        delete_override_reason=str(data.get("delete_override_reason") or "").strip(),
        acting_user=str(data.get("acting_user") or ""),
        sharing_profile=str(data.get("support_bundle_sharing_profile") or "external").strip()
        or "external",
    )


def _run_ingestion_plan(*, dryrun: bool, **data):
    request = _build_ingestion_request(dryrun=dryrun, **data)
    return run_ingestion(
        request, dryrun=dryrun, options=_ingestion_options(data), deps=_sync_deps()
    )


def _render_safe_diff(plan) -> dict:
    """Translate a ForwardIngestionPlan into a DiffSync-Diff-shaped dict.

    nautobot-ssot's diff renderer expects ``{model: {key: {"+": {...}, "-": {...}}}}``.
    The planner's diff_detail is a richer custom shape (mode/slices/snapshots) that
    crashes that template, so build the expected structure from the write
    operations. Returns an empty dict when there is nothing to show.
    """
    diff: dict[str, dict[str, dict[str, dict]]] = {}
    write_plan = getattr(plan, "write_plan", None)
    for op in getattr(write_plan, "operations", ()) or ():
        action = getattr(op, "action", "")
        if action == "no-change":
            continue
        fields = dict(getattr(op, "fields", {}) or {})
        if action == "delete":
            entry = {"-": fields}
        else:  # create / update (planner does not carry the prior state)
            entry = {"+": fields}
        diff.setdefault(op.model_slug, {})[op.record_key] = entry
    return diff


class ForwardInventoryDataSource(DataSource):  # pylint: disable=too-many-instance-attributes
    """SSoT DataSource wrapper for Forward inventory ingestion."""

    class_path = f"{__name__}.ForwardInventoryDataSource"
    name = "Forward Field Integration"
    grouping = "Forward Field Integration"
    description = (
        "Forward Field Integration — sync Forward Networks inventory, IPAM, and cloud "
        "data into Nautobot through the SSoT app."
    )
    read_only = False
    console_log_default = False
    dryrun_default = True
    hidden = False
    has_sensitive_variables = True
    supports_dryrun = True
    is_singleton = False
    soft_time_limit = 0
    time_limit = 0
    task_queues: tuple[str, ...] = ()

    base_url = StringVar(
        default="",
        required=False,
        description=(
            "Forward API URL; blank uses the selected profile. A different URL needs the password."
        ),
    )
    username = StringVar(required=False, description="Forward username.")
    password = StringVar(required=False, description="Forward password.")
    network_id = StringVar(required=False, description="Forward network ID.")
    snapshot_id = StringVar(
        default=LATEST_PROCESSED_SNAPSHOT,
        required=False,
        description="Specific snapshot ID or latestProcessed.",
    )
    fetch_all = BooleanVar(
        default=True,
        required=False,
        description="Fetch all NQE result pages.",
    )
    limit = IntegerVar(
        default=0,
        required=False,
        description="Page size override; 0 means use the client default.",
    )
    selected_models = StringVar(
        required=False,
        default="",
        description="Comma-separated model slugs to include in the sync, or leave blank to use the selected profile.",
    )
    sync_mode = ChoiceVar(
        choices=(
            ("", "Use selected profile"),
            ("network", "Network inventory only"),
            ("cloud", "Cloud inventory only"),
            ("all", "Network and cloud inventory"),
        ),
        default="",
        required=False,
        description="Select network inventory, native Nautobot cloud inventory, or both.",
    )
    device_vendors = StringVar(
        required=False,
        default="",
        description=(
            "Comma-separated Forward manufacturer enum values; blank uses the selected profile."
        ),
    )
    device_types = StringVar(
        required=False,
        default="",
        description=(
            "Comma-separated Forward functional device-class enum values; blank uses "
            "the selected profile."
        ),
    )
    device_models = StringVar(
        required=False,
        default="",
        description=(
            "Comma-separated exact hardware model values; blank uses the selected profile."
        ),
    )
    cloud_types = StringVar(
        required=False,
        default="",
        description="Comma-separated Forward cloud-type values; blank uses the selected profile.",
    )
    cloud_account_ids = StringVar(
        required=False,
        default="",
        description="Comma-separated Forward cloud account IDs; blank uses the selected profile.",
    )
    publish_queries = BooleanVar(
        default=False,
        required=False,
        description=(
            "Publish missing bundled NQEs to the organization repository before a non-dry-run sync."
        ),
    )
    overwrite_queries = BooleanVar(
        default=False,
        required=False,
        description=(
            "With publish_queries, replace committed query source that differs from "
            "the bundled contract."
        ),
    )
    profile_name = StringVar(
        required=False,
        default="",
        description="Name of the persisted Forward profile to use.",
    )
    verify_tls = BooleanVar(
        default=True,
        required=False,
        description="Validate Forward API TLS certificate.",
    )
    default_location_type_name = StringVar(
        required=False,
        default="",
        description="Default Nautobot location type used for write readiness.",
    )
    default_location_status_name = StringVar(
        required=False,
        default="",
        description="Default Nautobot location status used for write readiness.",
    )
    default_device_role_name = StringVar(
        required=False,
        default="",
        description="Default Nautobot device role used for write readiness.",
    )
    default_device_status_name = StringVar(
        required=False,
        default="",
        description="Default Nautobot device status used for write readiness.",
    )
    support_bundle_sharing_profile = ChoiceVar(
        choices=(
            ("external", "External support bundle"),
            ("internal", "Internal support bundle"),
        ),
        default="external",
        required=False,
        description="Redaction profile to use for the shared support bundle.",
    )
    delete_policy = ChoiceVar(
        choices=(
            ("ignore", "Ignore missing rows"),
            ("mark_inactive", "Mark missing rows inactive"),
            ("delete", "Delete missing rows"),
        ),
        default="ignore",
        required=False,
        description="How missing source rows should be handled.",
    )
    delete_override_reason = StringVar(
        required=False,
        default="",
        description=(
            "Reason to override a blocked delete (zero-rows / over-fraction safeguard). "
            "Recorded with the acting user in the run's delete audit."
        ),
    )

    class Meta:
        name = "Forward Field Integration"
        description = (
            "Forward Field Integration — sync Forward Networks inventory, IPAM, and cloud "
            "data into Nautobot through the SSoT app."
        )
        # data_source names the external system in the SSoT data-flow diagram.
        data_source = "Forward Networks"
        dryrun_default = True

    @classmethod
    def data_mappings(cls):
        """Describe the Forward query slices surfaced to the SSoT dashboard."""
        mappings = [
            DataMapping(
                source_name=f"Forward {mapping.slug}",
                source_url="",
                target_name=mapping.nautobot_scope,
                target_url="",
            )
            for mapping in CORE_MODEL_MAPPINGS
        ]
        mappings.extend(
            (
                DataMapping("Forward cloud accounts", "", "cloud.cloudaccount", ""),
                DataMapping("Forward cloud networks", "", "cloud.cloudnetwork", ""),
                DataMapping("Forward cloud services", "", "cloud.cloudservice", ""),
            )
        )
        return mappings

    @classmethod
    def config_information(cls):
        """Describe user-visible configuration without exposing sensitive values."""
        return {
            "Setup flow": "Use the Forward configuration page to save a profile, then select it from the SSoT job form.",
            "Forward API URL": "Optional job-time override when you do not want to use the saved profile value.",
            "Forward network": "Optional job-time override when you do not want to use the saved profile value.",
            "Forward TLS verification": "Optional override (on by default) for certificate validation against custom Forward hosts.",
            "Snapshot": f"Defaults to {LATEST_PROCESSED_SNAPSHOT}.",
            "Profile selection": "Uses a persisted profile by name or the default saved profile when available.",
            "Model selection": "Use selected_models to override a saved profile's enabled model set; leave it blank to use the profile defaults.",
            "Sync domain": "Choose network inventory, native Nautobot cloud inventory, or both.",
            "Device population": "Optional manufacturer, functional device-class, and hardware-model allowlists are applied in NQE. Filtered runs never delete or deactivate excluded objects.",
            "Cloud population": "Optional cloud-type and account-ID allowlists are applied after NQE execution so saved-query diffs remain available. Filtered cloud runs never delete excluded objects.",
            "Query input": "Bundled Forward NQE contracts only.",
            "Query lifecycle": "The job can publish and source-verify bundled NQEs explicitly; full snapshots use async query IDs and changed snapshots use strict NQE diffs.",
            "Write behavior": "SSoT dry run plans only; non-dry-run applies supported Nautobot writes.",
        }

    @staticmethod
    def _lookup_model_object(app_label: str, model_name: str, **lookup):
        if django_apps is None:
            return None
        candidates = tuple(
            dict.fromkeys(
                candidate
                for candidate in (
                    str(model_name or "").strip(),
                    str(model_name or "").strip().lower(),
                    str(model_name or "").strip().capitalize(),
                )
                if candidate
            )
        )
        for candidate in candidates:
            try:
                model = django_apps.get_model(app_label, candidate)
            except Exception:
                continue
            if model is None:
                continue
            manager = getattr(model, "objects", None)
            if manager is None or not hasattr(manager, "get"):
                continue
            try:
                return manager.get(**lookup)
            except Exception:
                continue
        return None

    def _lookup_by_name(self, app_label: str, model_name: str, unique_id: str):
        return self._lookup_model_object(app_label, model_name, name=unique_id)

    def _lookup_device_type(self, unique_id: str):
        found = self._lookup_model_object("dcim", "DeviceType", model=unique_id)
        if found is None:
            found = self._lookup_model_object("dcim", "DeviceType", name=unique_id)
        return found

    def _lookup_module_type(self, unique_id: str):
        found = self._lookup_model_object("dcim", "ModuleType", model=unique_id)
        if found is None:
            found = self._lookup_model_object("dcim", "ModuleType", name=unique_id)
        return found

    def _lookup_device_interface(self, unique_id: str):
        parts = _split_unique_id(unique_id)
        if len(parts) != 2:
            return None
        device = self.lookup_object("devices", parts[0])
        if device is None:
            return None
        return self._lookup_model_object("dcim", "Interface", device=device, name=parts[1])

    def _lookup_location_vid(self, unique_id: str):
        parts = _split_unique_id(unique_id)
        if len(parts) != 2:
            return None
        location = self.lookup_object("locations", parts[0])
        lookup = {"vid": int(parts[1])}
        if location is not None:
            lookup["location"] = location
        return self._lookup_model_object("ipam", "VLAN", **lookup)

    def _lookup_prefix_vrf(self, unique_id: str):
        parts = _split_unique_id(unique_id)
        if not parts:
            return None
        lookup = {"prefix": parts[0]}
        if len(parts) > 1 and parts[1] not in {"", "default"}:
            vrf = self.lookup_object("vrfs", parts[1])
            if vrf is not None:
                lookup["vrf"] = vrf
        return self._lookup_model_object("ipam", "Prefix", **lookup)

    def _lookup_device_interface_address_vrf(self, unique_id: str):
        parts = _split_unique_id(unique_id)
        if len(parts) != 4:
            return None
        device = self.lookup_object("devices", parts[0])
        if device is None:
            return None
        interface = self._lookup_model_object("dcim", "Interface", device=device, name=parts[1])
        if interface is None:
            return None
        lookup = {"address": parts[2]}
        if parts[3] not in {"", "default"}:
            vrf = self.lookup_object("vrfs", parts[3])
            if vrf is not None:
                lookup["vrf"] = vrf
        return self._lookup_model_object("ipam", "IPAddress", **lookup)

    def _lookup_device_name(self, unique_id: str):
        parts = _split_unique_id(unique_id)
        if len(parts) != 2:
            return None
        device = self.lookup_object("devices", parts[0])
        if device is None:
            return None
        return self._lookup_model_object("dcim", "InventoryItem", device=device, name=parts[1])

    def _lookup_device_module_bay(self, unique_id: str):
        parts = _split_unique_id(unique_id)
        if len(parts) != 2:
            return None
        device = self.lookup_object("devices", parts[0])
        if device is None:
            return None
        return self._lookup_model_object(
            "dcim", "Module", device=device, module_bay__position=parts[1]
        )

    @staticmethod
    def _mapping_for_lookup(model_name: str):
        model_slug = str(model_name or "").strip()
        if not model_slug:
            return None
        try:
            return sync_policies().model_mapping(model_slug)
        except Exception:
            pass
        for mapping in CORE_MODEL_MAPPINGS:
            if model_slug == mapping.nautobot_scope:
                return mapping
            scope_tail = mapping.nautobot_scope.split(".", 1)[-1]
            if model_slug == scope_tail:
                return mapping
        return None

    def lookup_object(self, model_name, unique_id):
        """Resolve a Nautobot object for SSoT log attribution when possible."""
        model_slug = str(model_name or "").strip()
        unique_id = str(unique_id or "").strip()
        if not model_slug or not unique_id:
            return None
        alias = LOOKUP_ALIASES.get(_normalized_lookup_key(model_slug))
        if alias is not None:
            if isinstance(alias, tuple):
                return self._lookup_by_name(alias[0], alias[1], unique_id)
            return getattr(self, alias)(unique_id)
        mapping = self._mapping_for_lookup(model_slug)
        if mapping is None:
            return None
        if mapping.lookup_strategy == "name":
            scope = mapping.nautobot_scope.split(".", 1)
            if len(scope) != 2:
                return None
            return self._lookup_by_name(scope[0], scope[1], unique_id)
        strategy = getattr(self, f"_lookup_{mapping.lookup_strategy}", None)
        if strategy is None:
            return None
        return strategy(unique_id)

    def run(self, *args, **kwargs):
        """Capture Forward-specific job inputs, then let SSoT own the run lifecycle."""
        self._forward_job_data = dict(kwargs)
        return super().run(*args, **kwargs)

    @staticmethod
    def _render_safe_diff(plan) -> dict:  # pragma: no cover - thin shim, see module fn
        return _render_safe_diff(plan)

    def sync_data(self, memory_profiling=False):
        """Run the existing Forward planner under the SSoT DataSource lifecycle."""
        del memory_profiling
        data = dict(getattr(self, "_forward_job_data", {}))
        data.pop("dryrun", None)
        # Capture the acting user so a delete override is attributable in the audit.
        acting_user = getattr(self, "user", None)
        if acting_user is not None:
            data["acting_user"] = str(getattr(acting_user, "username", "") or acting_user)
        result, plan, _write_execution = _run_ingestion_plan(
            dryrun=bool(getattr(self, "dryrun", True)),
            **data,
        )
        self.source_adapter = plan.source
        self.target_adapter = plan.target
        if getattr(self, "sync", None) is not None:
            # Feed the SSoT "View Diff" UI a DiffSync-Diff-shaped dict it can
            # render. The planner's rich diff_detail (mode/slices/snapshots) would
            # crash that template; it stays available in the result + support
            # bundle for operators who need the full picture.
            self.sync.diff = _render_safe_diff(plan)
            if hasattr(self.sync, "summary"):
                self.sync.summary = plan.diff_summary
            self.sync.save()
        if getattr(self, "logger", None):
            self.logger.info("Forward SSoT sync summary: %s", result["diff_summary"])
        return result


jobs = [ForwardInventoryDataSource]

try:  # feature-flagged, off by default
    from ...composition_root import datum_export_enabled

    if datum_export_enabled():
        from ..datum.jobs import DatumExportDataTarget

        jobs.append(DatumExportDataTarget)
except Exception:  # pragma: no cover - never let an optional feature break the main job
    pass

if all(hasattr(job, "class_path") for job in jobs):
    register_jobs(*jobs)
