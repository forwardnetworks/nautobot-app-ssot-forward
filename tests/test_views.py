from types import SimpleNamespace

import pytest

import forward_nautobot.views as views
from forward_nautobot.models import ForwardConnectionProfileRecord
from forward_nautobot.views import (
    ForwardConfigurationView,
    ForwardDiagnosticsView,
    ForwardHomeView,
    ForwardSliceDetailView,
    ForwardStatusView,
)


def _content_text(response):
    content = response.content
    return content.decode() if isinstance(content, bytes) else content


@pytest.fixture
def rendered(monkeypatch):
    """What each view hands its template; the templates are tested in test_pages.py."""
    calls = []

    def fake_render(request, template, context):
        calls.append(SimpleNamespace(template=template, **context))
        return SimpleNamespace(status_code=200, content="")

    monkeypatch.setattr(views, "render", fake_render)
    return calls


def test_home_view_lists_every_supported_slice(rendered):
    response = ForwardHomeView().get()

    assert response.status_code == 200
    assert rendered[-1].template == "forward_nautobot/home.html"
    assert {"devices", "modules", "ipv4_prefixes"} <= {row["slug"] for row in rendered[-1].slices}


def test_status_view_shows_operational_summary(rendered):
    response = ForwardStatusView().get()

    assert response.status_code == 200
    assert rendered[-1].template == "forward_nautobot/status.html"
    assert rendered[-1].verdict["title"] == "Not configured"


def test_diagnostics_view_summarizes_coverage_and_readiness(rendered):
    response = ForwardDiagnosticsView().get()

    assert response.status_code == 200
    assert rendered[-1].template == "forward_nautobot/diagnostics.html"
    assert rendered[-1].slices
    assert any("device-001" in row for entry in rendered[-1].packaged for row in entry["rows"])


def test_slice_detail_view_provides_raw_packaged_rows(rendered):
    response = ForwardSliceDetailView().get(model_slug="devices")

    assert response.status_code == 200
    assert rendered[-1].slug == "devices"
    assert rendered[-1].entry["contract_version"]
    assert any("device-001" in row for row in rendered[-1].rows)


def test_slice_detail_view_reports_an_unknown_slice(rendered):
    response = ForwardSliceDetailView().get(model_slug="nope")

    assert response.status_code == 200
    assert rendered[-1].entry is None


def _fields(call):
    return {field["name"]: field for group in call.form_groups for field in group["fields"]}


def test_configuration_view_offers_every_profile_field_once(rendered):
    ForwardConfigurationView().get()

    names = [field["name"] for group in rendered[-1].form_groups for field in group["fields"]]
    assert sorted(names) == sorted(views.FORWARD_PROFILE_FORM_FIELDS)
    for field in _fields(rendered[-1]).values():
        assert field["label"]
        assert f'id="{field["id"]}"' in field["control"]


@pytest.mark.parametrize(
    "profiles, title",
    [
        ((), "Not configured"),
        (({"last_failure": "query_failed"},), "Last run failed"),
        (({"default_device_role_name": ""},), "Write defaults are missing"),
        (({},), "Ready, not run yet"),
        (({"last_run_at": "2026-06-10T12:00:00"},), "Last recorded runs succeeded"),
        # One failing profile is not hidden by a later healthy one.
        (({"last_failure": "x"}, {"name": "b", "last_run_at": "t"}), "Last run failed"),
    ],
)
def test_the_verdict_states_the_worst_thing_first(monkeypatch, rendered, profiles, title):
    complete = {
        "name": "a",
        "default_location_type_name": "Building",
        "default_location_status_name": "Active",
        "default_device_role_name": "Access Switch",
        "default_device_status_name": "Active",
    }
    records = tuple(ForwardConnectionProfileRecord(**{**complete, **item}) for item in profiles)
    monkeypatch.setattr(views, "_iter_persisted_profile_records", lambda *_: records)

    ForwardStatusView().get()

    assert rendered[-1].verdict["title"] == title


def test_configuration_view_renders_profile_status(monkeypatch, rendered):
    class _FakeManager:
        def all(self):
            return [
                SimpleNamespace(
                    to_record=lambda: ForwardConnectionProfileRecord(
                        name="primary",
                        default_location_type_name="Building",
                        default_location_status_name="Active",
                        default_device_role_name="Access Switch",
                        default_device_status_name="Active",
                        delete_policy="mark_inactive",
                        is_default=True,
                        last_run_at="2026-06-10T12:00:00Z",
                        last_failure="none",
                        last_support_bundle="bundle-1",
                        last_query_reference="forward_devices.nqe",
                        last_query_mode="bundled_nqe_query_id_diff",
                    )
                )
            ]

    monkeypatch.setattr(views, "ForwardConnectionProfile", SimpleNamespace(objects=_FakeManager()))

    response = ForwardConfigurationView().get()

    assert response.status_code == 200
    call = rendered[-1]
    (profile,) = call.profiles
    assert call.ready_count == 1
    assert profile["name"] == "primary"
    assert profile["delete_policy"] == "mark_inactive"
    assert profile["last_run"] == "2026-06-10T12:00:00Z"
    assert profile["failure"] == ""
    assert profile["support_bundle"] == "bundle-1"
    assert profile["query_reference"] == "forward_devices.nqe"
    assert profile["query_mode"] == "bundled_nqe_query_id_diff"


def test_configuration_view_can_persist_profile(monkeypatch, rendered):
    class _StoredProfile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

        def save(self, update_fields=None):  # pragma: no cover - exercised by call path
            return None

        def to_record(self):
            return ForwardConnectionProfileRecord.from_mapping(self.__dict__)

    class _FakeManager:
        def __init__(self):
            self.rows = {}

        def all(self):
            return list(self.rows.values())

        def get(self, name):
            return self.rows[name]

        def update_or_create(self, name, defaults):
            row = self.rows.get(name)
            if row is None:
                row = _StoredProfile(name=name, **defaults)
                self.rows[name] = row
            else:
                row.__dict__.update(defaults)
            return row, True

    manager = _FakeManager()
    monkeypatch.setattr(views, "ForwardConnectionProfile", SimpleNamespace(objects=manager))

    response = ForwardConfigurationView().post(
        SimpleNamespace(
            POST={
                "name": "primary",
                "base_url": "https://fwd.example",
                "username": "alice",
                "password": "secret",
                "network_id": "net-fixture-1",
                "verify_tls": "0",
                "snapshot_id": "latestProcessed",
                "enabled_models": "devices,interfaces",
                "sync_mode": "cloud",
                "cloud_types": "TYPE_A,TYPE_B",
                "cloud_account_ids": "account-1,account-2",
                "query_contract_version": "v1",
                "default_location_type_name": "Building",
                "default_location_status_name": "Active",
                "default_device_role_name": "Access Switch",
                "default_device_status_name": "Active",
                "delete_policy": "mark_inactive",
                "is_default": "1",
            }
        )
    )

    assert response.status_code == 200
    call = rendered[-1]
    assert call.message == "Saved profile primary."
    assert call.error == ""
    assert [item["name"] for item in call.profiles] == ["primary"]
    assert call.profiles[0]["delete_policy"] == "mark_inactive"
    assert call.ready_count == 1
    assert "secret" not in _fields(call)["password"]["control"]
    assert "secret" not in str(vars(call))  # nothing handed to the template holds it
    assert manager.rows["primary"].enabled_models == ["devices", "interfaces"]
    assert manager.rows["primary"].sync_mode == "cloud"
    assert manager.rows["primary"].cloud_types == ["TYPE_A", "TYPE_B"]
    assert manager.rows["primary"].cloud_account_ids == ["account-1", "account-2"]
    assert manager.rows["primary"].is_default is True
    assert manager.rows["primary"].verify_tls is False


def test_configuration_view_rejects_invalid_profile(monkeypatch, rendered):
    class _FakeManager:
        def __init__(self):
            self.rows = {}

        def all(self):
            return list(self.rows.values())

        def update_or_create(self, name, defaults):  # pragma: no cover - should not be called
            raise AssertionError("invalid profile data should not be persisted")

    manager = _FakeManager()
    monkeypatch.setattr(views, "ForwardConnectionProfile", SimpleNamespace(objects=manager))

    response = ForwardConfigurationView().post(
        SimpleNamespace(
            POST={
                "name": "primary",
                "base_url": "not-a-url",
                "username": "alice",
                "password": "secret",
                "network_id": "net-fixture-1",
                "snapshot_id": "latestProcessed",
                "enabled_models": "devices,interfaces",
                "query_contract_version": "v1",
                "default_location_type_name": "Building",
                "default_location_status_name": "Active",
                "default_device_role_name": "Access Switch",
                "default_device_status_name": "Active",
                "delete_policy": "mark_inactive",
                "is_default": "1",
            }
        )
    )

    assert response.status_code == 200
    assert rendered[-1].message == ""
    assert "base_url" in rendered[-1].error
    assert manager.rows == {}


def test_bundle_record_roundtrip_persists_and_preserves_json():
    """The persisted bundle JSON survives from_mapping/as_dict and is preserved by
    with_run_history when a later (skipped/failed) run does not supply a new one."""
    rec = ForwardConnectionProfileRecord(name="p", last_support_bundle_json='{"a":1}')
    rehydrated = ForwardConnectionProfileRecord.from_mapping(rec.as_dict())
    assert rehydrated.last_support_bundle_json == '{"a":1}'
    # A run that supplies no bundle keeps the previous one.
    after_skip = rehydrated.with_run_history(last_run_at="t")
    assert after_skip.last_support_bundle_json == '{"a":1}'
    # A run that supplies a new bundle overwrites.
    after_run = rehydrated.with_run_history(last_support_bundle_json='{"b":2}')
    assert after_run.last_support_bundle_json == '{"b":2}'


def test_support_bundle_download_serves_persisted_bundle(monkeypatch):
    default = ForwardConnectionProfileRecord(
        name="primary", is_default=True, last_support_bundle_json='{"ok":true}'
    )
    other = ForwardConnectionProfileRecord(name="secondary", last_support_bundle_json='{"x":1}')
    monkeypatch.setattr(views, "_iter_persisted_profile_records", lambda *_: (default, other))

    response = views.ForwardSupportBundleDownloadView().get(request=SimpleNamespace(GET={}))
    assert response.status_code == 200
    assert _content_text(response) == '{"ok":true}'

    # explicit ?profile= selects that profile
    picked = views.ForwardSupportBundleDownloadView().get(
        request=SimpleNamespace(GET={"profile": "secondary"})
    )
    assert _content_text(picked) == '{"x":1}'


def test_support_bundle_download_404_when_no_bundle(monkeypatch):
    monkeypatch.setattr(views, "_iter_persisted_profile_records", lambda *_: ())
    response = views.ForwardSupportBundleDownloadView().get(request=SimpleNamespace(GET={}))
    assert response.status_code == 404
