"""UI views for Forward Field Integration."""

from __future__ import annotations

import json
from collections.abc import Mapping
from html import escape

try:
    from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
    from django.core.exceptions import PermissionDenied
    from django.http import HttpResponse
    from django.middleware.csrf import get_token
    from django.views import View
except ModuleNotFoundError:  # pragma: no cover - local compatibility import path

    class HttpResponse:  # type: ignore[too-many-ancestors]
        def __init__(self, content="", status=200, content_type="text/html"):
            self.content = content
            self.status_code = status
            self.content_type = content_type

    class View:  # type: ignore[too-many-ancestors]
        @classmethod
        def as_view(cls, *args, **kwargs):
            def _view(*view_args, **view_kwargs):
                instance = cls()
                if hasattr(instance, "get"):
                    return instance.get(*view_args, **view_kwargs)

            return _view

    class LoginRequiredMixin:  # type: ignore[no-redef]
        pass

    class PermissionRequiredMixin:  # type: ignore[no-redef]
        pass

    class PermissionDenied(Exception):  # type: ignore[no-redef]
        pass

    def get_token(request):  # type: ignore[no-redef]
        return ""


from .composition_root import (
    ForwardConnectionProfile,
    fixture_coverage,
    profile_records,
    save_profile_record_for_user,
)
from .forms import (
    DELETE_POLICY_CHOICES,
    FORWARD_PROFILE_FORM_FIELDS,
    SYNC_MODE_CHOICES,
    ForwardConnectionProfileForm,
)
from .integrations.forward.exceptions import ForwardConfigurationError
from .integrations.forward.ports.profile import (
    WRITE_DEFAULT_FIELD_NAMES,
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


def _render_profile_editor(
    profile: ForwardConnectionProfileRecord | None = None,
    *,
    values: Mapping[str, object] | None = None,
    message: str = "",
    error: str = "",
    request=None,
) -> str:
    csrf = ""
    if getattr(request, "META", None) is not None:
        token = escape(get_token(request))
        csrf = f'<input type="hidden" name="csrfmiddlewaretoken" value="{token}">'
    form = ForwardConnectionProfileForm()
    if hasattr(form, "fields"):
        field_names = tuple(form.fields)
    else:
        field_names = getattr(form, "field_names", FORWARD_PROFILE_FORM_FIELDS)
    # ``.items()`` gives one value per field; ``dict()`` of a QueryDict gives lists.
    source = values or (profile.as_dict() if profile is not None else {})
    values = dict(source.items())
    if message:
        message_html = f'<p class="success">{escape(message)}</p>'
    else:
        message_html = ""
    if error:
        error_html = f'<p class="error">{escape(error)}</p>'
    else:
        error_html = ""
    controls: list[str] = []
    for field_name in field_names:
        value = values.get(field_name, "")
        if field_name == "password":
            value = ""
        if field_name in {
            "enabled_models",
            "device_vendors",
            "device_types",
            "device_models",
            "cloud_types",
            "cloud_account_ids",
        } and isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value if str(item).strip())
        if field_name == "delete_policy":
            options = []
            for option_value, option_label in DELETE_POLICY_CHOICES:
                selected = " selected" if str(value or "ignore") == option_value else ""
                options.append(
                    f'<option value="{escape(option_value)}"{selected}>{escape(option_label)}</option>'
                )
            control = f'<select name="{escape(field_name)}">{"".join(options)}</select>'
        elif field_name == "sync_mode":
            options = []
            for option_value, option_label in SYNC_MODE_CHOICES:
                selected = " selected" if str(value or "network") == option_value else ""
                options.append(
                    f'<option value="{escape(option_value)}"{selected}>{escape(option_label)}</option>'
                )
            control = f'<select name="{escape(field_name)}">{"".join(options)}</select>'
        elif field_name in {"is_default", "verify_tls"}:
            checked = " checked" if bool(value) else ""
            control = f'<input type="checkbox" name="{escape(field_name)}" value="1"{checked}>'
        elif field_name == "password":
            control = f'<input type="password" name="{escape(field_name)}" value="">'
        else:
            control = (
                f'<input type="text" name="{escape(field_name)}" '
                f'value="{escape(str(value or ""))}">'
            )
        controls.append(f"<label><span>{escape(field_name)}</span>{control}</label>")
    return (
        '<form class="forward-profile-form" method="post">'
        f"{csrf}"
        f"{message_html}{error_html}"
        "<p>Profile editing is available here for the persisted connection profile.</p>"
        + "".join(controls)
        + '<button type="submit">Save profile</button>'
        + "</form>"
    )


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


def _render_status_lines(summary: dict[str, object]) -> str:
    profiles = summary.get("profiles", [])
    if not profiles:
        return (
            "<p>Last run: not recorded</p>"
            "<p>Write readiness: no persisted profiles</p>"
            "<p>Current policy: ignore</p>"
        )
    last_failure = str(summary.get("last_failure") or "")
    run_outcome = "clean" if not last_failure else "failed"
    lines = [
        f"<p>Last run: {escape(str(summary.get('last_run') or 'not recorded'))}</p>",
        f"<p>Run outcome: {escape(run_outcome)}</p>",
        f"<p>Last failure: {escape(last_failure or 'none')}</p>",
        '<p><a class="forward-action secondary" '
        'href="/plugins/forward_nautobot/support-bundle/">Download support bundle</a></p>',
        f"<p>Last support bundle: {escape(str(summary.get('last_support_bundle') or 'none'))}</p>",
        f"<p>Last query reference: {escape(str(summary.get('last_query_reference') or 'none'))}</p>",
        f"<p>Last query mode: {escape(str(summary.get('last_query_mode') or 'none'))}</p>",
        f"<p>Last snapshot: {escape(str(summary.get('last_snapshot_id') or 'none'))}</p>",
        f"<p>Current policy: {escape(str(summary.get('current_policy') or 'ignore'))}</p>",
        f"<p>Ready profiles: {int(summary.get('ready_profiles') or 0)}</p>",
        f"<p>Needs attention: {int(summary.get('needs_attention_profiles') or 0)}</p>",
    ]
    rows = [
        "<tr><th>Name</th><th>Last run</th><th>Last failure</th><th>Support bundle</th><th>Query reference</th><th>Query mode</th><th>Ready</th><th>Missing defaults</th><th>Delete policy</th></tr>"
    ]
    for profile in profiles:
        missing_defaults = ", ".join(profile.get("missing_defaults", [])) or "none"
        rows.append(
            "<tr>"
            f"<td>{escape(str(profile.get('name') or ''))}</td>"
            f"<td>{escape(str(profile.get('last_run') or 'not recorded'))}</td>"
            f"<td>{escape(str(profile.get('last_failure') or 'none'))}</td>"
            f"<td>{escape(str(profile.get('last_support_bundle') or 'none'))}</td>"
            f"<td>{escape(str(profile.get('last_query_reference') or profile.get('last_support_bundle') or 'none'))}</td>"
            f"<td>{escape(str(profile.get('last_query_mode') or 'none'))}</td>"
            f"<td>{'yes' if profile.get('write_ready') else 'no'}</td>"
            f"<td>{escape(missing_defaults)}</td>"
            f"<td>{escape(str(profile.get('delete_policy') or 'ignore'))}</td>"
            "</tr>"
        )
    return "".join(lines) + "<table>" + "".join(rows) + "</table>"


def _render_style_block() -> str:
    return """
<style>
.forward-shell {
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
  color: #102033;
  background: linear-gradient(180deg, #f6f8fb 0%, #edf3f8 100%);
  border: 1px solid #d9e2ec;
  border-radius: 20px;
  padding: 24px;
  box-shadow: 0 18px 40px rgba(16, 32, 51, 0.08);
}
.forward-hero {
  display: grid;
  gap: 14px;
  margin-bottom: 20px;
}
.forward-hero h1,
.forward-hero h2,
.forward-section h3,
.forward-section h4,
.forward-card h3 {
  margin: 0;
}
.forward-brand {
  display: flex;
  align-items: center;
  gap: 10px;
}
.forward-mark {
  width: 28px;
  height: 28px;
  flex: 0 0 auto;
}
.forward-kicker {
  text-transform: uppercase;
  letter-spacing: 0.12em;
  font-size: 12px;
  font-weight: 600;
  color: #ff3506;
}
.forward-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
}
.forward-card {
  background: rgba(255, 255, 255, 0.92);
  border: 1px solid #d9e2ec;
  border-radius: 16px;
  padding: 16px;
}
.forward-card .metric {
  font-size: 30px;
  font-weight: 700;
  line-height: 1;
  margin-top: 8px;
}
.forward-card .subtle,
.forward-section .subtle {
  color: #5f7386;
}
.forward-actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
.forward-action {
  display: inline-block;
  text-decoration: none;
  background: linear-gradient(135deg, #ff5a2b 0%, #ff3506 100%);
  color: #fff !important;
  padding: 10px 14px;
  border-radius: 999px;
}
.forward-action.secondary {
  background: #e4ebf2;
  color: #102033 !important;
}
.forward-section {
  margin-top: 20px;
}
.forward-table {
  width: 100%;
  border-collapse: collapse;
  overflow: hidden;
}
.forward-table th,
.forward-table td {
  text-align: left;
  padding: 10px 8px;
  border-bottom: 1px solid #d9e2ec;
  vertical-align: top;
}
.forward-taglist {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.forward-tag {
  display: inline-block;
  border-radius: 999px;
  padding: 5px 10px;
  background: #dce7f5;
  color: #102033;
  font-size: 12px;
}
.forward-panel {
  background: rgba(255, 255, 255, 0.9);
  border: 1px solid #d9e2ec;
  border-radius: 16px;
  padding: 16px;
}
.forward-stack {
  display: grid;
  gap: 12px;
}
.forward-json {
  background: #102033;
  color: #f5fbff;
  padding: 12px;
  border-radius: 12px;
  overflow-x: auto;
}
.forward-note-list {
  margin: 0;
  padding-left: 18px;
}
@media (max-width: 720px) {
  .forward-shell {
    padding: 16px;
    border-radius: 16px;
  }
}
</style>
"""


_BRAND_MARK = (
    '<svg class="forward-mark" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" '
    'aria-hidden="true">'
    '<defs><linearGradient id="ffi-hero" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#ff5a2b"/><stop offset="1" stop-color="#ff3506"/>'
    "</linearGradient></defs>"
    '<rect x="2" y="2" width="60" height="60" rx="16" fill="url(#ffi-hero)"/>'
    '<g fill="#fff"><path d="M18 20 L32 32 L18 44 Z"/><path d="M32 20 L46 32 L32 44 Z"/></g>'
    "</svg>"
)


def _render_page(title: str, body: str, *, kicker: str = "Forward Field Integration") -> str:
    return (
        _render_style_block()
        + '<div class="forward-shell">'
        + '<div class="forward-hero">'
        + '<div class="forward-brand">'
        + _BRAND_MARK
        + f'<div class="forward-kicker">{escape(kicker)}</div>'
        + "</div>"
        + f"<h1>{escape(title)}</h1>"
        + "</div>"
        + body
        + "</div>"
    )


def _render_metric_card(label: str, value: str, description: str = "") -> str:
    return (
        '<div class="forward-card">'
        f'<div class="subtle">{escape(label)}</div>'
        f'<div class="metric">{escape(value)}</div>'
        + (f'<div class="subtle">{escape(description)}</div>' if description else "")
        + "</div>"
    )


def _render_model_table() -> str:
    rows = [
        "<tr><th>Slice</th><th>Contract</th><th>Write mode</th><th>Missing-row policy</th></tr>"
    ]
    for mapping in CORE_MODEL_MAPPINGS:
        rows.append(
            "<tr>"
            f"<td>{escape(mapping.slug)}</td>"
            f"<td>{escape(mapping.forward_query_file)}</td>"
            f"<td>{escape(mapping.write_mode)}</td>"
            f"<td>{escape(mapping.missing_row_policy)}</td>"
            "</tr>"
        )
    return '<table class="forward-table">' + "".join(rows) + "</table>"


def _fixture_coverage_by_slug() -> dict[str, dict[str, object]]:
    return {str(entry["slug"]): dict(entry) for entry in fixture_coverage()}


def _render_coverage_table(coverage_by_slug: dict[str, dict[str, object]] | None = None) -> str:
    coverage_by_slug = coverage_by_slug or _fixture_coverage_by_slug()
    rows = [
        "<tr><th>Slice</th><th>Rows</th><th>Sample key</th><th>Contract</th><th>Detail</th></tr>"
    ]
    for entry in coverage_by_slug.values():
        rows.append(
            "<tr>"
            f"<td>{escape(str(entry['slug']))}</td>"
            f"<td>{int(entry['count'])}</td>"
            f"<td>{escape(str(entry['sample_key'] or 'none'))}</td>"
            f"<td>{escape(str(entry['contract_version']))}</td>"
            f'<td><a href="/plugins/forward_nautobot/slices/{escape(str(entry["slug"]))}/">Open</a></td>'
            "</tr>"
        )
    return '<table class="forward-table">' + "".join(rows) + "</table>"


def _render_coverage_details(coverage_by_slug: dict[str, dict[str, object]] | None = None) -> str:
    coverage_by_slug = coverage_by_slug or _fixture_coverage_by_slug()
    blocks: list[str] = []
    empty_rows_message = '<p class="subtle">No packaged rows available for this slice.</p>'
    for entry in coverage_by_slug.values():
        sample_rows = entry.get("sample_rows", ())
        serialized_rows = "".join(
            f"<pre>{escape(json.dumps(row, indent=2, sort_keys=True))}</pre>" for row in sample_rows
        )
        blocks.append(
            '<details class="forward-panel" style="margin-top: 12px;">'
            f"<summary><strong>{escape(str(entry['slug']))}</strong> "
            f"({int(entry['count'])} rows)</summary>"
            f'<p class="subtle">{escape(str(entry["description"]))}</p>'
            f"{serialized_rows or empty_rows_message}"
            "</details>"
        )
    return "".join(blocks)


def _render_dashboard_body(
    summary: dict[str, object], profiles: tuple[ForwardConnectionProfileRecord, ...]
) -> str:
    default_profile = next(
        (profile for profile in profiles if profile.is_default), profiles[0] if profiles else None
    )
    if default_profile is None:
        default_profile_name = "no saved profile"
        default_policy = "ignore"
        default_snapshot = "none"
    else:
        default_profile_name = default_profile.name
        default_policy = default_profile.effective_delete_policy
        default_snapshot = default_profile.last_snapshot_id or default_profile.snapshot_id or "none"
    cards = (
        _render_metric_card("Saved profiles", str(len(profiles)), "Profiles persist in Nautobot."),
        _render_metric_card(
            "Ready profiles",
            str(int(summary.get("ready_profiles") or 0)),
            "All write defaults set.",
        ),
        _render_metric_card(
            "Last snapshot",
            str(summary.get("last_snapshot_id") or default_snapshot),
            "Baseline used for diffs.",
        ),
        _render_metric_card(
            "Policy",
            str(summary.get("current_policy") or default_policy),
            "Delete handling for missing rows.",
        ),
    )
    sections = [
        '<div class="forward-grid">' + "".join(cards) + "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Demo flow</h3>"
        '<ol class="forward-note-list">'
        "<li>Create or select a persisted profile.</li>"
        "<li>Run the SSoT job against bundled contracts.</li>"
        "<li>Show the support bundle and last snapshot baseline.</li>"
        "<li>Explain how query-ID-backed runs switch to diffs when a baseline exists.</li>"
        "</ol>"
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Supported slices</h3>"
        f"{_render_model_table()}"
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Ingestion coverage</h3>"
        '<p class="subtle">Packaged fixture coverage for the supported slices.</p>'
        f"{_render_coverage_table()}"
        f"{_render_coverage_details()}"
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Operational notes</h3>"
        '<div class="forward-taglist">'
        '<span class="forward-tag">Async query-ID execution</span>'
        '<span class="forward-tag">Query-ID diffs</span>'
        '<span class="forward-tag">Redacted support bundles</span>'
        '<span class="forward-tag">No source-field normalization</span>'
        "</div>"
        f'<p class="subtle">Default profile: {escape(default_profile_name)}</p>'
        f'<p class="subtle">Current policy: {escape(str(summary.get("current_policy") or default_policy))}</p>'
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Actions</h3>"
        '<div class="forward-actions">'
        '<a class="forward-action" href="/plugins/forward_nautobot/diagnostics/">Open diagnostics</a>'
        '<a class="forward-action" href="/plugins/forward_nautobot/configuration/">Open configuration</a>'
        '<a class="forward-action secondary" href="/plugins/forward_nautobot/">Refresh overview</a>'
        "</div>"
        "</div>",
    ]
    return (
        '<p class="subtle">An operational view of the Forward SSoT integration in Nautobot 3.2/3.3.</p>'
        + "".join(sections)
    )


def _render_dashboard(
    summary: dict[str, object], profiles: tuple[ForwardConnectionProfileRecord, ...]
) -> str:
    return _render_page(
        "Forward Nautobot Dashboard",
        _render_dashboard_body(summary, profiles),
    )


def _render_diagnostics_body(
    summary: dict[str, object], profiles: tuple[ForwardConnectionProfileRecord, ...]
) -> str:
    coverage_by_slug = _fixture_coverage_by_slug()
    default_profile = next(
        (profile for profile in profiles if profile.is_default), profiles[0] if profiles else None
    )
    default_profile_name = (
        default_profile.name if default_profile is not None else "no saved profile"
    )
    sections = [
        '<p class="subtle">Operational coverage, readiness, and raw packaged row inspection for support and validation.</p>',
        '<div class="forward-actions">'
        '<a class="forward-action" href="/plugins/forward_nautobot/">Overview</a>'
        '<a class="forward-action secondary" href="/plugins/forward_nautobot/status/">Status</a>'
        '<a class="forward-action secondary" href="/plugins/forward_nautobot/configuration/">Configuration</a>'
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Coverage and readiness</h3>"
        '<div class="forward-stack">'
        f"{_render_metric_card('Saved profiles', str(len(profiles)), 'Profiles persist in Nautobot.')}"
        f"{_render_metric_card('Ready profiles', str(int(summary.get('ready_profiles') or 0)), 'All write defaults set.')}"
        f"{_render_metric_card('Last snapshot', str(summary.get('last_snapshot_id') or 'none'), 'Baseline used for diffs.')}"
        f"{_render_metric_card('Default profile', escape(default_profile_name), 'Persisted profile used for syncs.')}"
        "</div>"
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Ingestion coverage</h3>"
        '<p class="subtle">Packaged fixture coverage for the supported slices.</p>'
        '<p class="subtle">Raw packaged rows are available from each slice detail page.</p>'
        f"{_render_coverage_table(coverage_by_slug)}"
        f"{_render_coverage_details(coverage_by_slug)}"
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Operational status</h3>"
        f"{_render_status_lines(summary)}"
        "</div>",
        '<div class="forward-section forward-panel">'
        "<h3>Configuration</h3>"
        '<p class="subtle">Open Configuration to edit the persisted profile and defaults used by the sync path.</p>'
        '<div class="forward-actions">'
        '<a class="forward-action" href="/plugins/forward_nautobot/configuration/">Open configuration</a>'
        "</div>"
        "</div>",
    ]
    return "".join(sections)


def _render_slice_detail_body(model_slug: str) -> str:
    coverage_by_slug = _fixture_coverage_by_slug()
    entry = coverage_by_slug.get(model_slug)
    if entry is None:
        return (
            '<div class="forward-section forward-panel">'
            f'<p class="error">Unknown slice: {escape(model_slug)}</p>'
            '<div class="forward-actions">'
            '<a class="forward-action" href="/plugins/forward_nautobot/diagnostics/">Back to diagnostics</a>'
            "</div>"
            "</div>"
        )
    sample_rows = tuple(entry.get("sample_rows", ()))
    raw_rows = "".join(
        f'<pre class="forward-json">{escape(json.dumps(row, indent=2, sort_keys=True))}</pre>'
        for row in sample_rows
    )
    if not raw_rows:
        raw_rows = '<p class="subtle">No packaged rows available for this slice.</p>'
    return (
        '<div class="forward-section forward-panel">'
        f"<h3>{escape(str(entry['slug']))}</h3>"
        f'<p class="subtle">{escape(str(entry["description"]))}</p>'
        f"<p><strong>Contract version:</strong> {escape(str(entry['contract_version']))}</p>"
        f"<p><strong>Row count:</strong> {int(entry['count'])}</p>"
        f"<p><strong>Sample key:</strong> {escape(str(entry['sample_key'] or 'none'))}</p>"
        '<div class="forward-actions">'
        '<a class="forward-action" href="/plugins/forward_nautobot/diagnostics/">Back to diagnostics</a>'
        '<a class="forward-action secondary" href="/plugins/forward_nautobot/">Back to overview</a>'
        "</div>"
        "</div>"
        '<div class="forward-section forward-panel">'
        "<h3>Raw packaged rows</h3>"
        f"{raw_rows}"
        "</div>"
    )


class _ForwardView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """Every page needs a login and view permission on connection profiles."""

    permission_required = VIEW_PROFILE


class ForwardHomeView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        configuration = ForwardPluginConfiguration(
            default_profile_name="",
            profiles=profiles,
        )
        summary = configuration.status_summary()
        body = _render_dashboard(summary, profiles)
        return HttpResponse(body)


class ForwardDiagnosticsView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        configuration = ForwardPluginConfiguration(
            default_profile_name="",
            profiles=profiles,
        )
        summary = configuration.status_summary()
        body = _render_page(
            "Forward Diagnostics",
            _render_diagnostics_body(summary, profiles),
        )
        return HttpResponse(body)


class ForwardSliceDetailView(_ForwardView):
    def get(self, request=None, model_slug=None, *args, **kwargs):
        body = _render_page(
            "Forward Slice Detail",
            _render_slice_detail_body(str(model_slug or "").strip()),
        )
        return HttpResponse(body)


class ForwardStatusView(_ForwardView):
    def get(self, request=None, *args, **kwargs):
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        configuration = ForwardPluginConfiguration(
            default_profile_name="",
            profiles=profiles,
        )
        summary = configuration.status_summary()
        body = _render_page(
            "Forward Status",
            '<p class="subtle">A compact operational summary for reviews and troubleshooting.</p>'
            + _render_dashboard_body(summary, profiles)
            + '<div class="forward-section forward-panel">'
            "<h3>Operational status</h3>"
            '<p class="subtle">Current profile readiness and support state.</p>'
            "</div>"
            '<div class="forward-section forward-panel">'
            "<h3>Profile Status</h3>"
            f"{_render_status_lines(summary)}"
            "</div>",
        )
        return HttpResponse(body)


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
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        configuration = ForwardPluginConfiguration(
            default_profile_name="",
            profiles=profiles,
        )
        summary = configuration.status_summary()
        default_profile = configuration.get_default_profile()
        return HttpResponse(
            _render_page(
                "Forward Configuration",
                '<p class="subtle">Persistent connection profiles are modeled in forward_nautobot.models.</p>'
                '<div class="forward-section forward-panel">'
                "<h3>Profile Editor</h3>"
                f'<p class="subtle">Profile fields include connection settings, model slices, device-population filters, query contract version, and delete policy.</p>'
                f'<p class="subtle">Write prerequisites: {", ".join(WRITE_DEFAULT_FIELD_NAMES)}.</p>'
                f'<p class="subtle">Editable form fields: {", ".join(FORWARD_PROFILE_FORM_FIELDS)}</p>'
                f"{_render_profile_editor(default_profile, request=request)}"
                "</div>"
                '<div class="forward-section forward-panel">'
                "<h3>Profile Status</h3>"
                f"{_render_status_lines(summary)}"
                "</div>",
            )
        )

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
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        configuration = ForwardPluginConfiguration(
            default_profile_name=saved.name if saved is not None else "",
            profiles=profiles,
            metadata={
                "current_policy": saved.effective_delete_policy if saved is not None else "ignore",
            },
        )
        summary = configuration.status_summary()
        return HttpResponse(
            _render_page(
                "Forward Configuration",
                f"{_render_profile_editor(saved if saved is not None else None, values=payload, message=message, error=error, request=request)}"
                '<div class="forward-section forward-panel">'
                "<h3>Profile Status</h3>"
                f"{_render_status_lines(summary)}"
                "</div>",
            )
        )
