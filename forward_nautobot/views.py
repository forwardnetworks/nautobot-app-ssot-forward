"""UI views for Forward Field Integration.

Pages are Django templates on Nautobot's base layout (``templates/forward_nautobot``).
The views build plain context; the templates hold the markup.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.views import View

from .composition_root import (
    ForwardConnectionProfile,
    fixture_coverage,
    profile_records,
    save_profile_record_for_user,
)
from .forms import (
    FORWARD_PROFILE_FORM_FIELDS,
    ForwardConnectionProfileForm,
)
from .integrations.forward.ports.forward_api import ForwardConfigurationError
from .integrations.forward.ports.profile import (
    ForwardConnectionProfileRecord,
    ForwardPluginConfiguration,
)
from .integrations.forward.ports.sync import CORE_MODEL_MAPPINGS

VIEW_PROFILE = "forward_nautobot.view_forwardconnectionprofile"
ADD_PROFILE = "forward_nautobot.add_forwardconnectionprofile"
CHANGE_PROFILE = "forward_nautobot.change_forwardconnectionprofile"


def _iter_persisted_profile_records(user=None) -> tuple[ForwardConnectionProfileRecord, ...]:
    """The profiles ``user`` may view; none without a user (fails closed)."""
    manager = getattr(ForwardConnectionProfile, "objects", None)
    if hasattr(manager, "restrict"):
        manager = manager.none() if user is None else manager.restrict(user, "view")
    return profile_records(manager)


# Form layout: every entry of FORWARD_PROFILE_FORM_FIELDS appears in exactly one group.
_FIELD_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Connection",
        ("name", "base_url", "username", "password", "network_id", "verify_tls", "is_default"),
    ),
    (
        "What to sync",
        (
            "snapshot_id",
            "sync_mode",
            "enabled_models",
            "device_vendors",
            "device_types",
            "device_models",
            "cloud_types",
            "cloud_account_ids",
            "query_contract_version",
        ),
    ),
    (
        "Write defaults",
        (
            "default_location_type_name",
            "default_location_status_name",
            "default_device_role_name",
            "default_device_status_name",
            "delete_policy",
        ),
    ),
)

_FIELD_LABELS = {
    "base_url": "Base URL",
    "network_id": "Network ID",
    "verify_tls": "Verify TLS certificate",
    "is_default": "Use as the default profile",
    "snapshot_id": "Snapshot ID",
    "cloud_account_ids": "Cloud account IDs",
}

_CHECKBOX_FIELDS = frozenset({"is_default", "verify_tls"})
_SELECT_FIELDS = frozenset({"delete_policy", "sync_mode"})


def _form_value(name: str, value: object) -> object:
    """One stored or submitted value as the form control shows it."""
    if name == "password":
        return ""
    if name in _CHECKBOX_FIELDS:
        return str(value).strip().lower() in {"1", "true", "t", "yes", "on", "y"}
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value if str(item).strip())
    return str(value or "")


def _profile_form_groups(
    profile: ForwardConnectionProfileRecord | None = None,
    *,
    values: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """The editor's controls, grouped, from submitted values or the stored profile."""
    # ``.items()`` gives one value per field; ``dict()`` of a QueryDict gives lists.
    source = values or (profile.as_dict() if profile is not None else None)
    form = ForwardConnectionProfileForm()
    if source is not None:
        submitted = dict(source.items())
        form.initial = {
            name: _form_value(name, submitted.get(name)) for name in FORWARD_PROFILE_FORM_FIELDS
        }
        form.initial["delete_policy"] = form.initial["delete_policy"] or "ignore"
        form.initial["sync_mode"] = form.initial["sync_mode"] or "network"
    groups = []
    for title, names in _FIELD_GROUPS:
        fields = []
        for name in names:
            bound = form[name]
            checkbox = name in _CHECKBOX_FIELDS
            help_text = str(bound.help_text or "")
            if name == "password":
                help_text = "Leave blank to keep the stored password."
            attrs = {
                "class": "form-check-input"
                if checkbox
                else "form-select"
                if name in _SELECT_FIELDS
                else "form-control"
            }
            if checkbox:
                attrs["value"] = "1"
            if help_text:
                attrs["aria-describedby"] = f"{bound.id_for_label}-help"
            fields.append(
                {
                    "name": name,
                    "id": bound.id_for_label,
                    "label": _FIELD_LABELS.get(name, name.replace("_", " ").capitalize()),
                    "control": bound.as_widget(attrs=attrs),
                    "checkbox": checkbox,
                    "help": help_text,
                }
            )
        groups.append({"title": title, "fields": fields})
    return groups


def _profile_from_payload(
    payload: dict[str, object],
    *,
    existing: ForwardConnectionProfileRecord | None = None,
) -> ForwardConnectionProfileRecord:
    return ForwardConnectionProfileRecord.from_mapping(
        payload,
        default_name="job-profile",
        existing=existing,
    )


def _save_profile_record(
    record: ForwardConnectionProfileRecord,
    *,
    manager=None,
    user=None,
) -> ForwardConnectionProfileRecord | None:
    return save_profile_record_for_user(
        record,
        manager=manager or getattr(ForwardConnectionProfile, "objects", None),
        user=user,
    )


def _fixture_coverage_by_slug() -> dict[str, dict[str, object]]:
    return {str(entry["slug"]): dict(entry) for entry in fixture_coverage()}


def _failure(value: str) -> str:
    text = str(value or "").strip()
    return "" if text.lower() == "none" else text


def _run_state(failure: str, last_run: str) -> tuple[str, str]:
    """The state words and alert level for a profile's last recorded run."""
    if failure:
        return "Last run failed", "danger"
    if last_run:
        return "Last run succeeded", "success"
    return "Not run yet", "secondary"


def _profile_status(record: ForwardConnectionProfileRecord) -> dict[str, object]:
    """One profile's last recorded run, state first."""
    failure = _failure(record.last_failure)
    state, level = _run_state(failure, record.last_run_at)
    return {
        "name": record.name,
        "is_default": record.is_default,
        "state": state,
        "level": level,
        "failure": failure,
        "last_run": record.last_run_at,
        "snapshot": record.last_snapshot_id,
        "ready": record.write_ready,
        "missing_defaults": ", ".join(record.missing_write_defaults()),
        "delete_policy": record.effective_delete_policy,
        "support_bundle": record.last_support_bundle,
        "query_reference": record.last_query_reference,
        "query_mode": record.last_query_mode,
        "has_bundle": bool(record.last_support_bundle_json),
    }


def _verdict(statuses: list[dict[str, object]]) -> dict[str, str]:
    """The one-line answer at the top of a page, from the profiles the user may see."""
    if not statuses:
        return {
            "level": "warning",
            "title": "Not configured",
            "detail": "No connection profile is saved, or none is visible to you.",
        }
    failed = [str(item["name"]) for item in statuses if item["failure"]]
    if failed:
        return {
            "level": "danger",
            "title": "Last run failed",
            "detail": "Failed profiles: " + ", ".join(failed),
        }
    incomplete = [str(item["name"]) for item in statuses if not item["ready"]]
    if incomplete:
        return {
            "level": "warning",
            "title": "Write defaults are missing",
            "detail": "Profiles to complete: " + ", ".join(incomplete),
        }
    if not any(item["last_run"] for item in statuses):
        return {
            "level": "info",
            "title": "Ready, not run yet",
            "detail": "No run is recorded. Run the Forward sync job.",
        }
    return {
        "level": "success",
        "title": "Last recorded runs succeeded",
        "detail": "No visible profile reports a failure.",
    }


def _status_context(profiles: tuple[ForwardConnectionProfileRecord, ...]) -> dict[str, object]:
    statuses = [_profile_status(profile) for profile in profiles]
    default = ForwardPluginConfiguration(profiles=profiles).get_default_profile()
    return {
        "verdict": _verdict(statuses),
        "profiles": statuses,
        "profile_count": len(statuses),
        "ready_count": sum(1 for item in statuses if item["ready"]),
        "last_snapshot": default.last_snapshot_id if default is not None else "",
        "delete_policy": default.effective_delete_policy if default is not None else "ignore",
    }


def _slice_rows() -> list[dict[str, object]]:
    """The supported slices with their packaged fixture coverage."""
    coverage = _fixture_coverage_by_slug()
    rows = []
    for mapping in CORE_MODEL_MAPPINGS:
        entry = coverage.get(mapping.slug, {})
        rows.append(
            {
                "slug": mapping.slug,
                "query_file": mapping.forward_query_file,
                "write_mode": mapping.write_mode,
                "missing_row_policy": mapping.missing_row_policy,
                "count": entry.get("count", 0),
                "sample_key": entry.get("sample_key"),
                "contract_version": entry.get("contract_version"),
            }
        )
    return rows


def _raw_json(rows) -> list[str]:
    return [json.dumps(row, indent=2, sort_keys=True) for row in rows]


def forward_panel_context(user) -> dict[str, object]:
    """What the object panel may tell ``user`` about the sync profiles.

    Which profile synced an object is not stored, so these are profile facts and the
    template labels them so. Only the shown columns are read: no password, no bundle.
    """
    # Authentication first: EXEMPT_VIEW_PERMISSIONS gives anonymous users has_perm().
    if user is None or not user.is_authenticated or not user.has_perm(VIEW_PROFILE):
        return {"can_view_profiles": False, "profiles": []}
    rows = ForwardConnectionProfile.objects.restrict(user, "view").values(
        "name", "last_run_at", "last_failure", "last_snapshot_id"
    )
    profiles = []
    for row in rows:
        failure = _failure(row["last_failure"])
        profiles.append(
            {
                "name": row["name"],
                "state": _run_state(failure, row["last_run_at"])[0],
                "failure": failure,
                "snapshot": row["last_snapshot_id"],
            }
        )
    return {"can_view_profiles": True, "profiles": profiles}


class _ForwardView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """Every page needs a login and view permission on connection profiles."""

    permission_required = VIEW_PROFILE


def _page(request, name: str, context: dict[str, object]):
    return render(request, f"forward_nautobot/{name}.html", context)


def _visible(request) -> tuple[ForwardConnectionProfileRecord, ...]:
    return _iter_persisted_profile_records(getattr(request, "user", None))


class ForwardHomeView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        context = _status_context(_visible(request))
        context["slices"] = _slice_rows()
        return _page(request, "home", context)


class ForwardDiagnosticsView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        context = _status_context(_visible(request))
        context["slices"] = _slice_rows()
        context["packaged"] = [
            {
                "slug": slug,
                "count": entry["count"],
                "description": entry["description"],
                "rows": _raw_json(entry.get("sample_rows", ())),
            }
            for slug, entry in _fixture_coverage_by_slug().items()
        ]
        return _page(request, "diagnostics", context)


class ForwardSliceDetailView(_ForwardView):
    def get(self, request=None, model_slug=None, *args, **kwargs):
        slug = str(model_slug or "").strip()
        entry = _fixture_coverage_by_slug().get(slug)
        context = {"slug": slug, "entry": entry}
        if entry is not None:
            context["rows"] = _raw_json(entry.get("sample_rows", ()))
        return _page(request, "slice_detail", context)


class ForwardStatusView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        return _page(request, "status", _status_context(_visible(request)))


def _select_profile_for_bundle(profiles, requested_name: str = ""):
    """Pick the profile whose persisted bundle to serve: an explicit ?profile=,
    else the default profile, else the first with a stored bundle, else None."""
    profiles = list(profiles)
    if requested_name:
        for profile in profiles:
            if getattr(profile, "name", "") == requested_name:
                return profile
        return None
    for profile in profiles:
        if getattr(profile, "is_default", False) and getattr(
            profile, "last_support_bundle_json", ""
        ):
            return profile
    for profile in profiles:
        if getattr(profile, "last_support_bundle_json", ""):
            return profile
    return None


class ForwardSupportBundleDownloadView(_ForwardView):
    """Serve the last persisted (redacted) support bundle as a JSON download.

    nautobot-ssot keeps the JobResult, but the Forward support bundle otherwise
    lives only transiently in that result; persisting + serving it gives operators
    a one-click, shareable artifact for troubleshooting.
    """

    def get(self, request=None, *args, **kwargs):
        requested = ""
        params = getattr(request, "GET", None)
        if params is not None:
            requested = str(params.get("profile") or "").strip()
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        profile = _select_profile_for_bundle(profiles, requested)
        payload = getattr(profile, "last_support_bundle_json", "") if profile is not None else ""
        if not payload:
            return HttpResponse(
                "No support bundle has been captured yet. Run a sync first.",
                status=404,
                content_type="text/plain",
            )
        filename = f"forward-support-bundle-{getattr(profile, 'name', 'profile')}.json"
        response = HttpResponse(payload, content_type="application/json")
        try:
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
        except TypeError:  # pragma: no cover - stub HttpResponse without __setitem__
            pass
        return response


class ForwardConfigurationView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        profiles = _visible(request)
        context = _status_context(profiles)
        default_profile = ForwardPluginConfiguration(profiles=profiles).get_default_profile()
        context["form_groups"] = _profile_form_groups(default_profile)
        return _page(request, "configuration", context)

    def has_permission(self):
        if self.request.method == "POST":
            # Which of the two applies, and to which row, is decided at save time.
            user = self.request.user
            return user.has_perm(ADD_PROFILE) or user.has_perm(CHANGE_PROFILE)
        return super().has_permission()

    def post(self, request=None, *args, **kwargs):
        payload = getattr(request, "POST", None) or {}
        form = ForwardConnectionProfileForm(payload)
        user = getattr(request, "user", None)
        # Unrestricted, to tell an update from a create; the save itself is authorized.
        existing_profiles = profile_records(getattr(ForwardConnectionProfile, "objects", None))
        existing = None
        profile_name = str(payload.get("name") or "job-profile").strip() or "job-profile"
        for profile in existing_profiles:
            if profile.name == profile_name:
                existing = profile
                break
        saved = None
        message = ""
        error = ""
        manager = getattr(ForwardConnectionProfile, "objects", None)
        if existing is not None and hasattr(manager, "restrict"):
            # Before the password rule below, which would otherwise confirm a guessed URL.
            if not manager.restrict(user, "change").filter(name=existing.name).exists():
                raise PermissionDenied(f"Not permitted to change profile {existing.name}.")
        if form.is_valid():
            try:
                record = _profile_from_payload(form.cleaned_data, existing=existing)
                saved = _save_profile_record(record, user=user)
            except ForwardConfigurationError as exc:
                error = str(exc)
            except PermissionError as exc:
                raise PermissionDenied(str(exc)) from exc
            else:
                message = (
                    f"Saved profile {saved.name}."
                    if saved is not None
                    else "Profile save is unavailable in this environment."
                )
        else:
            error_parts: list[str] = []
            for field_name, field_errors in form.errors.items():
                joined = ", ".join(field_errors)
                error_parts.append(f"{field_name}: {joined}")
            error = "; ".join(error_parts) or "Profile validation failed."
        context = _status_context(_visible(request))
        context["form_groups"] = _profile_form_groups(saved, values=payload)
        context["message"] = message
        context["error"] = error
        return _page(request, "configuration", context)
