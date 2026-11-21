"""Job helpers for the Forward integration."""

from __future__ import annotations

import json
import re
from collections import namedtuple
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

from ...models import (
    SYNC_MODES,
    WRITE_DEFAULT_FIELD_NAMES,
    ForwardConnectionProfile,
    ForwardConnectionProfileRecord,
)
from .client import ForwardClient
from .cloud import ForwardCloudIngestionPlan, ForwardCloudIngestionPlanner
from .drift import explain_drift
from .models import LATEST_PROCESSED_SNAPSHOT, ForwardConnectionSettings
from .planner import ForwardIngestionPlanner, ForwardIngestionRequest
from .query_publishing import publish_bundled_queries
from .registry import CORE_MODEL_MAPPINGS, get_model_mapping
from .support import build_support_bundle_pair, classify_failure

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


def _split_csv(value):
    if not value:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    return tuple(part.strip() for part in str(value).split(",") if part.strip())


def _coerce_bool(value):
    if isinstance(value, bool):
        return value
    normalized = str(value or "").strip().lower()
    return normalized in {"1", "true", "yes", "on", "y"}


def _has_meaningful_profile_inputs(data) -> bool:
    profile_name = str(data.get("profile_name") or "").strip()
    if profile_name and profile_name not in {"job-profile", "plan-profile"}:
        return True
    for field_name in WRITE_DEFAULT_FIELD_NAMES:
        if str(data.get(field_name) or "").strip():
            return True
    delete_policy = str(data.get("delete_policy") or "ignore").strip()
    if delete_policy != "ignore":
        return True
    if str(data.get("sync_mode") or "").strip() in SYNC_MODES:
        return True
    return bool(_split_csv(data.get("cloud_types")) or _split_csv(data.get("cloud_account_ids")))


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
    manager = getattr(ForwardConnectionProfile, "objects", None)
    if manager is None or not hasattr(manager, "all"):
        return ()
    try:
        records = list(manager.all())
    except Exception:  # pragma: no cover - defensive
        return ()
    return tuple(
        record.to_record() if hasattr(record, "to_record") else record for record in records
    )


def _resolve_profile_record(**data):
    profile_name = str(data.get("profile_name") or "").strip()
    profiles = _iter_persisted_profile_records()
    selected = None
    if profile_name:
        for profile in profiles:
            if profile.name == profile_name:
                selected = profile
                break
    elif profiles:
        for profile in profiles:
            if profile.is_default:
                selected = profile
                break
        if selected is None:
            selected = profiles[0]

    if selected is not None:
        return ForwardConnectionProfileRecord.from_mapping(
            data,
            default_name=selected.name,
            existing=selected,
        )
    if profile_name or _has_meaningful_profile_inputs(data):
        return ForwardConnectionProfileRecord.from_mapping(
            data,
            default_name=profile_name or "job-profile",
        )
    return None


def _save_profile_record(
    record: ForwardConnectionProfileRecord,
    *,
    manager=None,
) -> ForwardConnectionProfileRecord | None:
    manager = manager or getattr(ForwardConnectionProfile, "objects", None)
    if manager is None:
        return None
    existing = None
    if hasattr(manager, "get"):
        try:
            existing = manager.get(name=record.name)
        except Exception:  # pragma: no cover - defensive
            existing = None
    if existing is not None and not record.password:
        record = replace(record, password=str(getattr(existing, "password", "") or ""))
    data = record.as_dict()
    data["enabled_models"] = list(record.enabled_models)
    defaults = {key: value for key, value in data.items() if key != "name"}
    if hasattr(manager, "update_or_create"):
        obj, _created = manager.update_or_create(name=record.name, defaults=defaults)
    elif existing is not None:
        obj = existing
        for key, value in defaults.items():
            setattr(obj, key, value)
        if hasattr(obj, "save"):
            obj.save()
    elif hasattr(manager, "create"):
        obj = manager.create(name=record.name, **defaults)
    else:  # pragma: no cover - defensive
        return None

    if record.is_default and hasattr(manager, "all"):
        try:
            for other in manager.all():
                if getattr(other, "name", None) == record.name:
                    continue
                if getattr(other, "is_default", False):
                    other.is_default = False
                    if hasattr(other, "save"):
                        other.save(update_fields=["is_default"])
        except Exception:  # pragma: no cover - defensive
            pass

    return obj.to_record() if hasattr(obj, "to_record") else record


def _build_connection_settings(**data):
    return ForwardConnectionSettings(
        base_url=data["base_url"],
        username=data.get("username") or "",
        password=data.get("password") or "",
        network_id=data.get("network_id") or "",
        snapshot_id=data.get("snapshot_id") or LATEST_PROCESSED_SNAPSHOT,
        verify_tls=_coerce_bool(data["verify_tls"]) if "verify_tls" in data else True,
    )


def _build_ingestion_request(*, dryrun: bool, **data):
    connection_profile = _resolve_profile_record(**data)
    selected_models = _split_csv(data.get("selected_models"))
    if not selected_models and connection_profile is not None:
        selected_models = tuple(connection_profile.enabled_models)
    limit = int(data.get("limit") or 0)
    if connection_profile is None and dryrun and not _has_meaningful_profile_inputs(data):
        connection_profile = None
    if connection_profile is not None:
        connection = connection_profile.to_connection_settings()
    else:
        connection = _build_connection_settings(**data)

    def _filter_values(field_name: str) -> tuple[str, ...]:
        requested = _split_csv(data.get(field_name))
        if requested or connection_profile is None:
            return requested
        return tuple(getattr(connection_profile, field_name, ()) or ())

    requested_sync_mode = str(data.get("sync_mode") or "").strip().lower()
    sync_mode = (
        requested_sync_mode
        if requested_sync_mode in SYNC_MODES
        else str(getattr(connection_profile, "sync_mode", "network") or "network")
    )

    return ForwardIngestionRequest(
        connection=connection,
        model_names=selected_models,
        fetch_all=bool(data.get("fetch_all", True)),
        limit=limit or None,
        snapshot_id=data.get("snapshot_id") or LATEST_PROCESSED_SNAPSHOT,
        connection_profile=connection_profile,
        sync_mode=sync_mode,
        device_vendors=_filter_values("device_vendors"),
        device_types=_filter_values("device_types"),
        device_models=_filter_values("device_models"),
        cloud_types=_filter_values("cloud_types"),
        cloud_account_ids=_filter_values("cloud_account_ids"),
    )


def _contrib_include_cloud() -> bool:
    """Whether the contrib path also syncs cloud accounts/networks/services.
    On by default; disable in PLUGINS_CONFIG:
    ``PLUGINS_CONFIG = {"forward_nautobot": {"contrib_include_cloud": False}}``."""
    try:
        from django.conf import settings

        return bool(
            (settings.PLUGINS_CONFIG or {})
            .get("forward_nautobot", {})
            .get("contrib_include_cloud", True)
        )
    except Exception:
        return True


def _contrib_include_cables() -> bool:
    """Whether the contrib path also imports inferred interface cables (topology).
    On by default; disable in PLUGINS_CONFIG:
    ``PLUGINS_CONFIG = {"forward_nautobot": {"contrib_include_cables": False}}``."""
    try:
        from django.conf import settings

        return bool(
            (settings.PLUGINS_CONFIG or {})
            .get("forward_nautobot", {})
            .get("contrib_include_cables", True)
        )
    except Exception:
        return True


def _record_applied_overrides(profile, plan, write_execution) -> None:
    """Keep a durable row for any delete override that was actually applied.

    A delete override is a deliberate bypass of a safety control, and the support
    bundle that also carries it is replaced by the next run.
    """
    if profile is None:
        return
    from .override_history import record_delete_overrides

    record_delete_overrides(
        profile_name=str(getattr(profile, "name", "") or ""),
        snapshot_id=str(plan.diff_detail.get("current_snapshot_id") or ""),
        write_execution=write_execution,
    )


def _run_ingestion_plan(*, dryrun: bool, **data):
    request = _build_ingestion_request(dryrun=dryrun, **data)
    client = ForwardClient(request.connection)
    query_publication: dict = {}
    planner = ForwardIngestionPlanner(client)
    cloud_plan: ForwardCloudIngestionPlan | None = None
    try:
        if _coerce_bool(data.get("publish_queries")):
            if dryrun:
                query_publication = {"status": "skipped", "reason": "SSoT dry run"}
            else:
                query_publication = publish_bundled_queries(
                    client,
                    overwrite=_coerce_bool(data.get("overwrite_queries")),
                )
                if query_publication.get("status") != "pass":
                    raise RuntimeError(
                        "Bundled Forward NQE publication/source verification did not pass."
                    )
        plan = planner.run(request)
        if request.cloud_enabled and not plan.diff_detail.get("skipped"):
            if not _contrib_include_cloud():
                raise RuntimeError(
                    "Cloud sync is disabled by the forward_nautobot contrib_include_cloud setting."
                )
            cloud_plan = ForwardCloudIngestionPlanner(client).run(
                source_url=request.connection.base_url,
                network_id=str(request.connection.network_id or ""),
                current_snapshot_id=str(plan.diff_detail.get("current_snapshot_id") or ""),
                baseline_snapshot_id=str(plan.diff_detail.get("baseline_snapshot_id") or ""),
                cloud_types=request.cloud_types,
                cloud_account_ids=request.cloud_account_ids,
                limit=request.limit or request.connection.nqe_page_size,
                snapshot_metrics=dict(
                    plan.diff_detail.get("snapshot_completeness", {}).get("failure_counts") or {}
                ),
            )
            plan.reports = (*plan.reports, *cloud_plan.reports)
            plan.diff_detail["cloud"] = cloud_plan.as_dict()
        plan.write_plan.configuration_status.update(
            {
                "sync_mode": request.sync_mode,
                "cloud_enabled": request.cloud_enabled,
                "cloud_filtered_scope": request.cloud_filtered_scope,
            }
        )
    except Exception as exc:
        # A hard failure (auth/TLS/network/NQE) must leave a failure trace on the
        # profile so the operator does not see a stale "last success". Record it
        # without advancing last_snapshot_id, then re-raise so SSoT marks the job
        # failed.
        if not dryrun and request.connection_profile is not None:
            # The exception already carries the failing slice + Forward query
            # (planner._slice_fetch_error); append a compact API-usage tail so the
            # operator sees whether throttling/retries contributed. Never let
            # telemetry access crash the failure-recording path itself.
            usage_note = ""
            try:
                # Reading ``counters`` builds the SDK client. If building it was
                # what failed, building it again raises here and would replace the
                # original error and skip recording the failure at all.
                counters = getattr(client, "counters", None)
                if counters is not None:
                    usage = counters.as_dict()
                    usage_note = (
                        f" [api: {usage['nqe_query_calls']} nqe, {usage['http_retries']} retries, "
                        f"{usage['http_429']} 429s]"
                    )
            except Exception:  # noqa: BLE001 - telemetry must never mask the real failure
                usage_note = ""
            from .explain import explain_failure

            explanation = explain_failure(exc).one_line()
            failed = request.connection_profile.with_run_history(
                last_run_at=datetime.now().isoformat(timespec="seconds"),
                last_failure=(
                    f"error: {type(exc).__name__}: {exc}"[:440] + usage_note + f" [{explanation}]"
                ),
            )
            _save_profile_record(failed)
        raise
    write_execution: dict = {}
    profile = request.connection_profile
    override_reason = str(data.get("delete_override_reason") or "").strip()
    from .delete_policy import DeleteControls

    controls = DeleteControls(
        override=bool(override_reason),
        override_reason=override_reason,
        user=str(data.get("acting_user") or ""),
    )
    allow_delete = (
        getattr(profile, "effective_delete_policy", "ignore") == "delete"
        and not request.filtered_scope
        and bool(plan.diff_detail.get("destructive_reconciliation_enabled", True))
    )
    if not dryrun and request.network_enabled:
        # Write through nautobot-ssot contrib CRUD across the network model set.
        # Deletes are opt-in via the profile's delete_policy, gated per model
        # (zero-rows / fraction) by the governor and by managed-object
        # ownership, and an operator can force past a governance block with a
        # recorded override reason.
        from . import contrib_sync

        source_records = {
            slug: [dict(rec.fields) for rec in recs.values()]
            for slug, recs in plan.source.records.items()
        }
        try:
            network_summaries = contrib_sync.run_contrib_full_sync(
                source_records=source_records,
                profile=profile,
                dryrun=False,
                client=client,
                network_id=str(request.connection.network_id or ""),
                snapshot_id=plan.diff_detail.get("current_snapshot_id"),
                include_cloud=False,
                include_cables=_contrib_include_cables(),
                allow_delete=allow_delete,
                filtered_scope=request.filtered_scope,
                delete_controls=controls,
            )
        except Exception as exc:
            # The core sync can have applied deletes under an override before a
            # later domain failed. Keep the audit row for what already happened.
            _record_applied_overrides(
                profile, plan, {"summaries": getattr(exc, "partial_summaries", None) or {}}
            )
            raise
        write_execution = {"engine": "contrib", "summaries": network_summaries}

    if cloud_plan is not None:
        if "summaries" not in write_execution:
            if write_execution:
                write_execution = {
                    "engine": "mixed",
                    "summaries": {"network": write_execution},
                }
            else:
                write_execution = {"engine": "contrib", "summaries": {}}
        if cloud_plan.should_sync:
            from . import contrib_sync

            cloud_summary = contrib_sync.run_contrib_cloud_sync(
                account_rows=[dict(row) for row in cloud_plan.account_rows],
                network_rows=[dict(row) for row in cloud_plan.network_rows],
                service_rows=[dict(row) for row in cloud_plan.service_rows],
                dryrun=dryrun,
                # Cloud target ownership is not broad enough for safe removal yet.
                # NQE deletion deltas remain reported but never applied.
                allow_delete=False,
                delete_controls=controls,
            )
            write_execution["summaries"]["cloud"] = cloud_summary
            for source_key, target_key in (
                ("create", "create"),
                ("update", "update"),
                ("no-change", "no-change"),
                ("delete", "deleted"),
            ):
                value = cloud_summary.get(source_key, 0)
                if isinstance(value, int):
                    plan.diff_summary[target_key] = plan.diff_summary.get(target_key, 0) + value
                    plan.write_plan.summary[target_key] = (
                        plan.write_plan.summary.get(target_key, 0) + value
                    )
        else:
            write_execution["summaries"]["cloud"] = {
                "skipped": (
                    "no selected cloud accounts"
                    if cloud_plan.as_dict().get("scope_empty")
                    else "no relevant cloud changes"
                )
            }

    if not dryrun and write_execution:
        _record_applied_overrides(profile, plan, write_execution)

    failure_classification = (
        "clean"
        if dryrun and not plan.configuration_status.get("profile_provided")
        else classify_failure(
            write_summary=plan.write_summary,
            configuration_status=plan.configuration_status,
        )
    )
    if not dryrun and write_execution:
        failure_classification = str(
            write_execution.get("failure_classification") or failure_classification
        )

    bundle = {}
    shared_bundle = {}
    profile_status = {}
    if plan.diff_detail.get("skipped") and request.connection_profile is not None:
        # Snapshot unchanged — no NQE ran, no report to build.
        # Still stamp last_run_at so the UI reflects when we last checked.
        run_at = datetime.now().isoformat(timespec="seconds")
        prof = request.connection_profile.with_run_history(
            last_run_at=run_at,
            last_failure="",
        )
        if not dryrun:
            saved_profile = _save_profile_record(prof)
            if saved_profile is not None:
                prof = saved_profile
        profile_status = prof.status_record(last_run=run_at).as_dict()
    elif plan.reports:
        source_summary = plan.source_summary
        if cloud_plan is not None:
            source_summary = {**source_summary, "cloud": cloud_plan.as_dict()}
        _delete_governance = {
            domain: summary["delete_governance"]
            for domain, summary in (write_execution.get("summaries") or {}).items()
            if isinstance(summary, dict) and "delete_governance" in summary
        }
        bundle, shared_bundle = build_support_bundle_pair(
            plan.reports[0],
            source_summary=source_summary,
            target_summary=plan.target_summary,
            write_summary=plan.write_summary,
            diff_summary=plan.diff_summary,
            write_policy=plan.write_plan.slice_policies,
            configuration_status=plan.configuration_status,
            failure_classification=failure_classification,
            diagnostics={
                "write_summary": plan.write_summary,
                "configuration_status": plan.configuration_status,
                "diff_summary": plan.diff_summary,
                "write_policy": plan.write_plan.slice_policies,
                "diff_detail": plan.diff_detail,
                "write_execution_summary": write_execution.get("summary", {}),
                # Forward REST transport telemetry (retries/throttle/429/NQE calls)
                # — invisible to nautobot-ssot, which only tracks object CRUD.
                "api_usage": client.counters.as_dict(),
                "nqe_executions": client.nqe_execution_telemetry(),
                # "Top changed fields across the run" rollup (names + counts only) —
                # the scan-by-eye aggregate ssot's object-by-object diff cannot give.
                "changed_fields_top": plan.write_plan.diff_detail.get("changed_fields_top", {}),
                "changed_fields_by_model": plan.write_plan.diff_detail.get("changed_fields", {}),
                # Per-domain delete governance audit (blocks / overrides / who-why-when).
                "delete_governance": _delete_governance,
                # What would change and why, in operator terms (counts and field names).
                "drift_explanations": explain_drift(
                    plan.write_plan.diff_detail, plan.configuration_status, _delete_governance
                ),
            },
            sharing_profile=str(data.get("support_bundle_sharing_profile") or "external").strip()
            or "external",
        )
        bundle = bundle.as_dict()
        if request.connection_profile is not None:
            is_clean = failure_classification == "clean"
            prof = request.connection_profile.with_run_history(
                last_run_at=str(bundle.get("generated_at") or ""),
                last_failure="" if is_clean else str(failure_classification or ""),
                last_support_bundle=str(bundle.get("query_reference") or ""),
                # Persist the redacted bundle so the Status page can offer a
                # one-click download (the full bundle otherwise lives only in the
                # transient job result). Useful on failures too, not just clean runs.
                last_support_bundle_json=json.dumps(shared_bundle, separators=(",", ":")),
                last_query_reference=str(bundle.get("query_reference") or ""),
                last_query_mode=str(plan.reports[0].query_mode or ""),
                # Only advance the snapshot baseline on a clean run. Advancing it on
                # a failed/blocked run would let skip-if-same-snapshot skip
                # re-syncing a snapshot whose write never succeeded.
                last_snapshot_id=str(plan.reports[0].snapshot_id or "") if is_clean else "",
                last_scope_fingerprint=(
                    str(plan.diff_detail.get("current_scope_fingerprint") or "") if is_clean else ""
                ),
            )
            # Persist run history on EVERY non-dryrun run (clean or not) so the
            # Status/Diagnostics UI reflects failures instead of the last success.
            if not dryrun:
                saved_profile = _save_profile_record(prof)
                if saved_profile is not None:
                    prof = saved_profile
            profile_status = prof.status_record(
                last_run=str(bundle.get("generated_at") or "not recorded")
            ).as_dict()

    result = {
        "reports": [report.as_dict() for report in plan.reports],
        "source_summary": {
            **plan.source_summary,
            **({"cloud": cloud_plan.as_dict()} if cloud_plan is not None else {}),
        },
        "target_summary": plan.target_summary,
        "write_summary": plan.write_summary,
        "configuration_status": plan.configuration_status,
        "failure_classification": failure_classification,
        "write_execution": write_execution,
        "diff_summary": plan.diff_summary,
        "support_bundle": bundle,
        "support_bundle_shared": shared_bundle,
        "profile_status": profile_status,
        "query_publication": query_publication,
    }
    return result, plan, write_execution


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

    base_url = StringVar(default="https://fwd.app", description="Forward API URL.")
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
            return get_model_mapping(model_slug)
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
    from ..datum.flag import datum_export_enabled

    if datum_export_enabled():
        from ..datum.jobs import DatumExportDataTarget

        jobs.append(DatumExportDataTarget)
except Exception:  # pragma: no cover - never let an optional feature break the main job
    pass

if all(hasattr(job, "class_path") for job in jobs):
    register_jobs(*jobs)
