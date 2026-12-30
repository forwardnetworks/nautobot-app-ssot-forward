"""The sync use case: one Forward-to-Nautobot ingestion run.

Moved here from ``jobs._run_ingestion_plan``, which is now a thin wrapper that builds
``SyncDeps`` from the job module and calls ``run_ingestion``. Every collaborator with I/O
(the Forward client, the planners' adapters, the contrib writer, the profile store and the
override recorder) arrives through ``deps``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from .cloud import ForwardCloudIngestionPlan
from .delete_policy import DeleteControls
from .drift import explain_drift
from .explain import explain_failure
from .models import LATEST_PROCESSED_SNAPSHOT, ForwardConnectionSettings
from .planner import ForwardIngestionRequest
from .ports.sync import IngestionOptions, SyncDeps
from .profile import SYNC_MODES, WRITE_DEFAULT_FIELD_NAMES, ForwardConnectionProfileRecord
from .query_publishing import publish_bundled_queries
from .support import build_support_bundle_pair, classify_failure

logger = logging.getLogger(__name__)


def _split_csv(value):
    if not value:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    return tuple(part.strip() for part in str(value).split(",") if part.strip())


def coerce_bool(value):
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


def resolve_profile_record(data: Mapping[str, Any], *, profiles: Sequence[Any]):
    """The profile a run uses: the named one, else the default, else one built from the inputs."""
    profile_name = str(data.get("profile_name") or "").strip()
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


def build_connection_settings(data: Mapping[str, Any]):
    return ForwardConnectionSettings(
        base_url=str(data.get("base_url") or "").strip() or "https://fwd.app",
        username=data.get("username") or "",
        password=data.get("password") or "",
        network_id=data.get("network_id") or "",
        snapshot_id=data.get("snapshot_id") or LATEST_PROCESSED_SNAPSHOT,
        verify_tls=coerce_bool(data["verify_tls"]) if "verify_tls" in data else True,
    )


def build_ingestion_request(
    data: Mapping[str, Any], *, dryrun: bool, profiles: Sequence[Any]
) -> ForwardIngestionRequest:
    """Turn the job's inputs and the persisted profiles into one ingestion request."""
    connection_profile = resolve_profile_record(data, profiles=profiles)
    selected_models = _split_csv(data.get("selected_models"))
    if not selected_models and connection_profile is not None:
        selected_models = tuple(connection_profile.enabled_models)
    limit = int(data.get("limit") or 0)
    if connection_profile is None and dryrun and not _has_meaningful_profile_inputs(data):
        connection_profile = None
    if connection_profile is not None:
        connection = connection_profile.to_connection_settings()
    else:
        connection = build_connection_settings(data)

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


def record_applied_overrides(profile, plan, write_execution, *, recorder) -> None:
    """Keep a durable row for any delete override that was actually applied.

    A delete override is a deliberate bypass of a safety control, and the support
    bundle that also carries it is replaced by the next run.
    """
    if profile is None:
        return
    recorder(
        profile_name=str(getattr(profile, "name", "") or ""),
        snapshot_id=str(plan.diff_detail.get("current_snapshot_id") or ""),
        write_execution=write_execution,
    )


def _record_run_failure(request, client, exc, *, dryrun: bool, deps: SyncDeps) -> None:
    """Leave a failure trace on the profile, without advancing its snapshot baseline."""
    if dryrun or request.connection_profile is None:
        return
    try:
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
        explanation = explain_failure(exc).one_line()
        deps.save_profile(
            request.connection_profile.with_run_history(
                last_run_at=datetime.now().isoformat(timespec="seconds"),
                last_failure=(
                    f"error: {type(exc).__name__}: {exc}"[:440] + usage_note + f" [{explanation}]"
                ),
            )
        )
    except Exception:  # noqa: BLE001 - the caller is about to raise the real failure
        logger.exception("Could not record the failed Forward sync on its connection profile")


def run_ingestion(
    request: Any, *, dryrun: bool, options: IngestionOptions, deps: SyncDeps
) -> tuple[dict, Any, dict]:
    """Publish, plan, merge cloud, write through contrib, and record the run on the profile."""
    client = deps.forward_client(request.connection)
    query_publication: dict = {}
    planner = deps.ingestion_planner(client)
    cloud_plan: ForwardCloudIngestionPlan | None = None
    try:
        if options.publish_queries:
            if dryrun:
                query_publication = {"status": "skipped", "reason": "SSoT dry run"}
            else:
                query_publication = publish_bundled_queries(
                    client,
                    overwrite=options.overwrite_queries,
                )
                if query_publication.get("status") != "pass":
                    raise RuntimeError(
                        "Bundled Forward NQE publication/source verification did not pass."
                    )
        plan = planner.run(request)
        if request.cloud_enabled and not plan.diff_detail.get("skipped"):
            if not deps.include_cloud():
                raise RuntimeError(
                    "Cloud sync is disabled by the forward_nautobot contrib_include_cloud setting."
                )
            cloud_plan = deps.cloud_planner(client).run(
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
        _record_run_failure(request, client, exc, dryrun=dryrun, deps=deps)
        raise
    try:
        write_execution: dict = {}
        profile = request.connection_profile
        override_reason = options.delete_override_reason
        controls = DeleteControls(
            override=bool(override_reason),
            override_reason=override_reason,
            user=options.acting_user,
        )
        deletes_requested = getattr(profile, "effective_delete_policy", "ignore") == "delete"
        # A diff carries only changed rows while contrib reconciles whole tables, so a
        # run whose network source came from nqe-diffs holds every removal (#18). One
        # contrib model is built from several slices, so the hold is per run.
        diff_sourced = bool(plan.write_plan.delta_mode)
        if deletes_requested and diff_sourced:
            plan.diff_detail["removal_hold"] = "diff_sourced"
        allow_delete = (
            deletes_requested
            and not diff_sourced
            and not request.filtered_scope
            and bool(plan.diff_detail.get("destructive_reconciliation_enabled", True))
        )
        if not dryrun and request.network_enabled:
            # Write through nautobot-ssot contrib CRUD across the network model set.
            # Deletes are opt-in via the profile's delete_policy, gated per model
            # (zero-rows / fraction) by the governor and by managed-object
            # ownership, and an operator can force past a governance block with a
            # recorded override reason.
            source_records = {
                slug: [dict(rec.fields) for rec in recs.values()]
                for slug, recs in plan.source.records.items()
            }
            try:
                network_summaries = deps.contrib.run_contrib_full_sync(
                    source_records=source_records,
                    profile=profile,
                    dryrun=False,
                    client=client,
                    network_id=str(request.connection.network_id or ""),
                    snapshot_id=plan.diff_detail.get("current_snapshot_id"),
                    include_cloud=False,
                    include_cables=deps.include_cables(),
                    allow_delete=allow_delete,
                    filtered_scope=request.filtered_scope,
                    delete_controls=controls,
                )
            except Exception as exc:
                # The core sync can have applied deletes under an override before a
                # later domain failed. Keep the audit row for what already happened.
                deps.record_overrides(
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
                cloud_summary = deps.contrib.run_contrib_cloud_sync(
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
            deps.record_overrides(profile, plan, write_execution)
    except Exception as exc:
        _record_run_failure(request, client, exc, dryrun=dryrun, deps=deps)
        raise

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
            saved_profile = deps.save_profile(prof)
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
            sharing_profile=options.sharing_profile,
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
                saved_profile = deps.save_profile(prof)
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
