from importlib import import_module
from types import SimpleNamespace

import pytest

from forward_nautobot import config, menu
from forward_nautobot.integrations.forward import CORE_MODEL_SLUGS
from forward_nautobot.models import ForwardConnectionProfileRecord

try:
    from forward_nautobot.integrations.forward.client import ForwardClient
except ModuleNotFoundError:  # pragma: no cover - local shell without test deps
    ForwardClient = None

try:
    import forward_nautobot.integrations.forward.jobs as jobs_module
    from forward_nautobot.integrations.forward.jobs import (
        ForwardInventoryDataSource,
        _build_ingestion_request,
    )
except ModuleNotFoundError:  # pragma: no cover - local shell without test deps
    jobs_module = None
    _build_ingestion_request = None
    ForwardInventoryDataSource = None

try:
    from .test_client import _mock_transport
except ModuleNotFoundError:  # pragma: no cover - local shell without test deps
    _mock_transport = None


def _require_jobs_module():
    global jobs_module, _build_ingestion_request, ForwardInventoryDataSource

    try:
        jobs_module = import_module("forward_nautobot.integrations.forward.jobs")
        _build_ingestion_request = getattr(jobs_module, "_build_ingestion_request", None)
        ForwardInventoryDataSource = getattr(jobs_module, "ForwardInventoryDataSource", None)
    except ModuleNotFoundError:  # pragma: no cover - environment without optional dependencies
        jobs_module = None
        _build_ingestion_request = None
        ForwardInventoryDataSource = None

    if (
        jobs_module is None
        or ForwardInventoryDataSource is None
        or _build_ingestion_request is None
    ):
        pytest.skip("Forward job tests require the full dependency set.")


def _require_httpx():
    if ForwardClient is None or _mock_transport is None:
        pytest.skip("httpx-backed Forward client tests require the full test dependency set.")


def test_plugin_config_metadata():
    assert config.name == "forward_nautobot"
    assert config.base_url == "forward"
    assert config.verbose_name == "Forward Field Integration"
    assert config.jobs == "integrations.forward.jobs"


def test_navigation_surface_exists():
    assert menu.label == "Forward Field Integration"
    assert len(menu.groups) == 2


def test_navigation_does_not_link_to_empty_ssot_job_run():
    for _group_label, items in menu.groups:
        for item in items:
            assert item.link.startswith("plugins:forward_nautobot:")
            assert "job_run_by_class_path" not in item.link
            for button in getattr(item, "buttons", ()) or ():
                assert getattr(button, "link", "")
                assert "class_path': ''" not in str(getattr(button, "link", ""))


def test_core_model_registry_is_seeded():
    assert CORE_MODEL_SLUGS[:4] == (
        "locations",
        "platforms",
        "device_types",
        "devices",
    )


def test_ssot_job_module_registers_only_one_sync_job():
    _require_jobs_module()
    assert jobs_module.jobs == [ForwardInventoryDataSource]


def test_ssot_data_source_metadata():
    _require_jobs_module()
    mappings = ForwardInventoryDataSource.data_mappings()
    class_path = "forward_nautobot.integrations.forward.jobs.ForwardInventoryDataSource"

    assert ForwardInventoryDataSource.Meta.name == "Forward Field Integration"
    assert ForwardInventoryDataSource.Meta.data_source == "Forward Networks"
    assert ForwardInventoryDataSource.class_path == class_path
    assert ForwardInventoryDataSource.class_path.count(".") >= 4
    assert ForwardInventoryDataSource.name == "Forward Field Integration"
    assert ForwardInventoryDataSource.grouping == "Forward Field Integration"
    assert ForwardInventoryDataSource.description == (
        "Forward Field Integration — sync Forward Networks inventory, IPAM, and cloud "
        "data into Nautobot through the SSoT app."
    )
    assert ForwardInventoryDataSource.console_log_default is False
    assert ForwardInventoryDataSource.dryrun_default is True
    assert ForwardInventoryDataSource.hidden is False
    assert ForwardInventoryDataSource.soft_time_limit == 0
    assert ForwardInventoryDataSource.time_limit == 0
    assert ForwardInventoryDataSource.has_sensitive_variables is True
    assert ForwardInventoryDataSource.is_singleton is False
    assert ForwardInventoryDataSource.task_queues == ()
    assert not hasattr(ForwardInventoryDataSource, "query_mode")
    assert ForwardInventoryDataSource.config_information()["Profile selection"] == (
        "Uses a persisted profile by name or the default saved profile when available."
    )
    assert ForwardInventoryDataSource.config_information()["Query input"] == (
        "Bundled Forward NQE contracts only."
    )
    assert ForwardInventoryDataSource.config_information()["Model selection"] == (
        "Use selected_models to override a saved profile's enabled model set; leave it blank to use the profile defaults."
    )
    assert mappings[0].source_name == "Forward locations"
    assert mappings[0].target_name == "dcim.location"


def test_ssot_data_source_uses_persisted_profile_selection(monkeypatch):
    _require_jobs_module()
    _require_httpx()
    stored_profile = ForwardConnectionProfileRecord(
        name="primary",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="snap-2",
        enabled_models=("devices",),
        default_location_type_name="Building",
        default_location_status_name="Active",
        default_device_role_name="Access Switch",
        default_device_status_name="Active",
        delete_policy="mark_inactive",
        is_default=True,
    )
    captured = {"writes": 0}

    class _FakeManager:
        def all(self):
            return [SimpleNamespace(to_record=lambda: stored_profile)]

    def _client_factory(settings):
        captured["settings"] = settings
        return ForwardClient(settings, transport=_mock_transport())

    monkeypatch.setattr(
        jobs_module,
        "ForwardConnectionProfile",
        SimpleNamespace(objects=_FakeManager()),
    )
    monkeypatch.setattr(
        jobs_module,
        "ForwardClient",
        _client_factory,
        raising=True,
    )

    job = ForwardInventoryDataSource()
    result = job.run(
        profile_name="primary",
        selected_models="",
        snapshot_id="snap-2",
        fetch_all=False,
        limit=1,
        dryrun=True,
    )

    assert captured["settings"].base_url == "https://fwd.example"
    assert captured["settings"].network_id == "net-1"
    assert captured["writes"] == 0
    assert result["source_summary"]["model_counts"]["devices"] == 2
    assert result["configuration_status"]["profile_provided"] is True
    assert result["profile_status"]["last_failure"] == ""  # clean run records no failure
    assert result["profile_status"]["last_support_bundle"] == "forward_devices.nqe"
    assert result["profile_status"]["last_query_reference"] == "forward_devices.nqe"
    assert result["profile_status"]["last_query_mode"] == "bundled_nqe_query_id_async"
    assert result["profile_status"]["last_snapshot_id"] == "snap-2"


def test_render_safe_diff_shape():
    _require_jobs_module()
    op = lambda slug, key, action, fields: SimpleNamespace(  # noqa: E731
        model_slug=slug, record_key=key, action=action, fields=fields
    )
    plan = SimpleNamespace(
        write_plan=SimpleNamespace(
            operations=(
                op("locations", "A", "create", {"name": "A"}),
                op("devices", "d1", "update", {"name": "d1", "location": "A"}),
                op("devices", "d2", "delete", {"name": "d2"}),
                op("devices", "d3", "no-change", {"name": "d3"}),
            )
        )
    )
    diff = jobs_module._render_safe_diff(plan)
    assert diff["locations"]["A"] == {"+": {"name": "A"}}
    assert diff["devices"]["d1"] == {"+": {"name": "d1", "location": "A"}}
    assert diff["devices"]["d2"] == {"-": {"name": "d2"}}
    assert "d3" not in diff["devices"]  # no-change is omitted
    # Every entry is render-safe ({"+"/"-"} only).
    for slice_diff in diff.values():
        for entry in slice_diff.values():
            assert set(entry).issubset({"+", "-"})


def test_run_ingestion_plan_persists_failure_on_hard_error(monkeypatch):
    """A hard planner failure on a non-dryrun run records last_failure to the
    profile and does NOT advance last_snapshot_id, then re-raises."""
    _require_jobs_module()
    _require_httpx()
    from forward_nautobot.integrations.forward.exceptions import ForwardClientError

    stored_profile = ForwardConnectionProfileRecord(
        name="primary",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="snap-2",
        enabled_models=("devices",),
        last_snapshot_id="snap-1",
        is_default=True,
    )
    saved = {}

    class _FakeManager:
        def all(self):
            return [SimpleNamespace(to_record=lambda: stored_profile)]

    class _BoomPlanner:
        def __init__(self, client, **_adapters):
            pass

        def run(self, request):
            err = ForwardClientError("bad credentials")
            err.kind = "ForwardAuthError"
            raise err

    monkeypatch.setattr(
        jobs_module, "ForwardConnectionProfile", SimpleNamespace(objects=_FakeManager())
    )
    monkeypatch.setattr(jobs_module, "ForwardClient", lambda settings: object(), raising=True)
    monkeypatch.setattr(jobs_module, "ForwardIngestionPlanner", _BoomPlanner, raising=True)
    monkeypatch.setattr(
        jobs_module, "_save_profile_record", lambda prof: saved.setdefault("prof", prof)
    )

    with pytest.raises(ForwardClientError):
        jobs_module._run_ingestion_plan(
            dryrun=False,
            profile_name="primary",
            selected_models="",
            snapshot_id="snap-2",
            fetch_all=False,
            limit=1,
        )

    assert "prof" in saved, "failed run must persist a profile record"
    assert saved["prof"].last_failure.startswith("error:")
    # The operator is told what kind of failure it was and what to check first.
    assert "[authentication:" in saved["prof"].last_failure
    assert "Next:" in saved["prof"].last_failure
    assert saved["prof"].last_snapshot_id == "snap-1"  # baseline not advanced on failure


def test_build_ingestion_request_uses_profile_models_and_selected_overrides(monkeypatch):
    _require_jobs_module()
    stored_profile = ForwardConnectionProfileRecord(
        name="primary",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="latestProcessed",
        enabled_models=("devices", "interfaces"),
        sync_mode="cloud",
        cloud_types=("TYPE_A",),
        cloud_account_ids=("account-1",),
        default_location_type_name="Building",
        default_location_status_name="Active",
        default_device_role_name="Access Switch",
        default_device_status_name="Active",
        delete_policy="mark_inactive",
        is_default=True,
    )

    class _FakeManager:
        def all(self):
            return [SimpleNamespace(to_record=lambda: stored_profile)]

    monkeypatch.setattr(
        jobs_module,
        "ForwardConnectionProfile",
        SimpleNamespace(objects=_FakeManager()),
    )

    request = _build_ingestion_request(
        dryrun=True,
        profile_name="primary",
        selected_models="",
        snapshot_id="latestProcessed",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
    )

    assert request.model_names == ("devices", "interfaces")
    assert request.connection.base_url == "https://fwd.example"
    assert request.connection.snapshot_id == "latestProcessed"
    assert request.connection.verify_tls is True
    assert request.sync_mode == "cloud"
    assert request.cloud_types == ("TYPE_A",)
    assert request.cloud_account_ids == ("account-1",)

    override_request = _build_ingestion_request(
        dryrun=True,
        profile_name="primary",
        selected_models="locations,devices",
        snapshot_id="latestProcessed",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
    )

    assert override_request.model_names == ("locations", "devices")
    assert override_request.connection.verify_tls is True

    direct_connection_request = _build_ingestion_request(
        dryrun=True,
        profile_name="",
        selected_models="",
        snapshot_id="latestProcessed",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        verify_tls="false",
    )
    assert direct_connection_request.connection.verify_tls is False


def test_cloud_only_dryrun_uses_native_cloud_sync_without_network_writer(monkeypatch):
    _require_jobs_module()
    _require_httpx()
    import forward_nautobot.integrations.forward.contrib_sync as contrib_sync
    from forward_nautobot.integrations.forward.cloud import ForwardCloudIngestionPlan
    from forward_nautobot.integrations.forward.models import ForwardSyncReport

    stored_profile = ForwardConnectionProfileRecord(
        name="cloud-profile",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        sync_mode="cloud",
        cloud_types=("TYPE_A",),
        cloud_account_ids=("account-1",),
        is_default=True,
    )
    captured = {"cloud_sync": 0, "network_write": 0}

    class _FakeManager:
        def all(self):
            return [SimpleNamespace(to_record=lambda: stored_profile)]

    class _FakeCloudPlanner:
        def __init__(self, client):
            captured["cloud_client"] = client

        def run(self, **kwargs):
            captured["cloud_kwargs"] = kwargs
            report = ForwardSyncReport(
                mode="preview",
                source_url="https://fwd.example",
                network_id="net-1",
                snapshot_id=kwargs["current_snapshot_id"],
                query_mode="bundled_nqe_query_id_async",
                query_reference="forward_cloud_accounts.nqe",
                query_contract_version="v1",
                row_count=1,
                rows=({"account_id": "account-1", "cloud_type": "TYPE_A"},),
                planned_models=("cloud_accounts",),
            )
            return ForwardCloudIngestionPlan(
                account_rows=(
                    {
                        "account_id": "account-1",
                        "name": "Account One",
                        "cloud_type": "TYPE_A",
                    },
                ),
                network_rows=(),
                service_rows=(),
                reports=(report,),
                should_sync=True,
                detail={"selected_account_count": 1, "scope_empty": False},
            )

    def _cloud_sync(**kwargs):
        captured["cloud_sync"] += 1
        captured["cloud_sync_kwargs"] = kwargs
        return {"create": 1, "update": 0, "delete": 0}

    def _forbidden_network_sync(**kwargs):
        captured["network_write"] += 1
        raise AssertionError("cloud-only mode must not run the network sync")

    monkeypatch.setattr(
        jobs_module, "ForwardConnectionProfile", SimpleNamespace(objects=_FakeManager())
    )
    monkeypatch.setattr(
        jobs_module,
        "ForwardClient",
        lambda settings: ForwardClient(settings, transport=_mock_transport()),
    )
    monkeypatch.setattr(jobs_module, "ForwardCloudIngestionPlanner", _FakeCloudPlanner)
    monkeypatch.setattr(contrib_sync, "run_contrib_full_sync", _forbidden_network_sync)
    monkeypatch.setattr(contrib_sync, "run_contrib_cloud_sync", _cloud_sync)

    result, plan, write_execution = jobs_module._run_ingestion_plan(
        dryrun=True,
        profile_name="cloud-profile",
        snapshot_id="snap-2",
        fetch_all=True,
        limit=1000,
    )

    assert captured["network_write"] == 0
    assert captured["cloud_sync"] == 1
    assert captured["cloud_sync_kwargs"]["dryrun"] is True
    assert captured["cloud_sync_kwargs"]["allow_delete"] is False
    assert captured["cloud_kwargs"]["cloud_types"] == ("TYPE_A",)
    assert captured["cloud_kwargs"]["cloud_account_ids"] == ("account-1",)
    assert plan.source_summary == {"model_counts": {}, "model_slugs": []}
    assert result["source_summary"]["cloud"]["account_count"] == 1
    assert write_execution["summaries"]["cloud"]["create"] == 1


def test_ssot_lookup_object_resolves_real_objects(monkeypatch):
    _require_jobs_module()

    class _FakeManager:
        def __init__(self, *records):
            self.records = list(records)

        @staticmethod
        def _resolve_value(record, key):
            value = record
            for part in str(key).split("__"):
                value = getattr(value, part)
            return value

        def get(self, **lookup):
            for record in self.records:
                if all(self._resolve_value(record, key) == value for key, value in lookup.items()):
                    return record
            raise LookupError(lookup)

    class _FakeApps:
        def __init__(self, models):
            self.models = models

        def get_model(self, app_label, model_name):
            return self.models[(app_label, model_name)]

    location = SimpleNamespace(name="SITE-ALPHA")
    location_type = SimpleNamespace(name="Building")
    platform = SimpleNamespace(name="NX-9000")
    device_type = SimpleNamespace(name="NX-9000", model="NX-9000")
    device = SimpleNamespace(name="device-alpha-01")
    interface = SimpleNamespace(device=device, name="Ethernet1/1")
    role = SimpleNamespace(name="Access Switch")
    status = SimpleNamespace(name="Active")
    manufacturer = SimpleNamespace(name="Cisco")
    module_type = SimpleNamespace(name="Line Card", model="Line Card")
    vlan = SimpleNamespace(location=location, vid=100)
    vrf = SimpleNamespace(name="BLUE")
    prefix = SimpleNamespace(prefix="10.0.0.0/24")
    ip_address = SimpleNamespace(address="10.10.10.1/24", vrf=vrf)
    ip_address_default = SimpleNamespace(address="10.10.10.2/24")
    inventory_item = SimpleNamespace(device=device, name="Chassis")
    module = SimpleNamespace(device=device, module_bay=SimpleNamespace(position="Bay 1"))

    models = {
        ("dcim", "Location"): SimpleNamespace(objects=_FakeManager(location)),
        ("dcim", "LocationType"): SimpleNamespace(objects=_FakeManager(location_type)),
        ("dcim", "Platform"): SimpleNamespace(objects=_FakeManager(platform)),
        ("dcim", "DeviceType"): SimpleNamespace(objects=_FakeManager(device_type)),
        ("dcim", "Device"): SimpleNamespace(objects=_FakeManager(device)),
        ("dcim", "Interface"): SimpleNamespace(objects=_FakeManager(interface)),
        ("dcim", "Manufacturer"): SimpleNamespace(objects=_FakeManager(manufacturer)),
        ("dcim", "ModuleType"): SimpleNamespace(objects=_FakeManager(module_type)),
        ("extras", "Role"): SimpleNamespace(objects=_FakeManager(role)),
        ("extras", "Status"): SimpleNamespace(objects=_FakeManager(status)),
        ("ipam", "VLAN"): SimpleNamespace(objects=_FakeManager(vlan)),
        ("ipam", "VRF"): SimpleNamespace(objects=_FakeManager(vrf)),
        ("ipam", "Prefix"): SimpleNamespace(objects=_FakeManager(prefix)),
        ("ipam", "IPAddress"): SimpleNamespace(objects=_FakeManager(ip_address)),
        ("dcim", "InventoryItem"): SimpleNamespace(objects=_FakeManager(inventory_item)),
        ("dcim", "Module"): SimpleNamespace(objects=_FakeManager(module)),
    }
    models[("ipam", "IPAddress")].objects.records.append(ip_address_default)
    monkeypatch.setattr(jobs_module, "django_apps", _FakeApps(models))

    job = ForwardInventoryDataSource()

    assert job.lookup_object("locations", "SITE-ALPHA") is location
    assert job.lookup_object("location_type", "Building") is location_type
    assert job.lookup_object("dcim.locationtype", "Building") is location_type
    assert job.lookup_object("platforms", "NX-9000") is platform
    assert job.lookup_object("dcim.platform", "NX-9000") is platform
    assert job.lookup_object("device_types", "NX-9000") is device_type
    assert job.lookup_object("dcim.devicetype", "NX-9000") is device_type
    assert job.lookup_object("manufacturer", "Cisco") is manufacturer
    assert job.lookup_object("dcim.manufacturer", "Cisco") is manufacturer
    assert job.lookup_object("role", "Access Switch") is role
    assert job.lookup_object("extras.role", "Access Switch") is role
    assert job.lookup_object("status", "Active") is status
    assert job.lookup_object("extras.status", "Active") is status
    assert job.lookup_object("module_type", "Line Card") is module_type
    assert job.lookup_object("dcim.moduletype", "Line Card") is module_type
    assert job.lookup_object("devices", "device-alpha-01") is device
    assert job.lookup_object("interfaces", "device-alpha-01|Ethernet1/1") is interface
    assert job.lookup_object("vlans", "SITE-ALPHA|100") is vlan
    assert job.lookup_object("ipam.vlan", "SITE-ALPHA|100") is vlan
    assert (
        job.lookup_object("ip_addresses", "device-alpha-01|Ethernet1/1|10.10.10.1/24|BLUE")
        is ip_address
    )
    assert job.lookup_object("ipv4_prefixes", "10.0.0.0/24|default") is prefix
    assert job.lookup_object("inventory_items", "device-alpha-01|Chassis") is inventory_item
    assert job.lookup_object("dcim.inventoryitem", "device-alpha-01|Chassis") is inventory_item
    assert job.lookup_object("modules", "device-alpha-01|Bay 1") is module
    assert job.lookup_object("dcim.module", "device-alpha-01|Bay 1") is module
    assert (
        job.lookup_object("ip_addresses", "device-alpha-01|Ethernet1/1|10.10.10.2/24|default")
        is ip_address_default
    )


def test_ssot_data_source_run_preserves_job_inputs_for_sync(monkeypatch):
    _require_jobs_module()
    captured = {}

    def _sync_data(self, memory_profiling=False):
        captured["memory_profiling"] = memory_profiling
        captured["dryrun"] = self.dryrun
        captured["job_data"] = dict(getattr(self, "_forward_job_data", {}))
        return {"ok": True}

    monkeypatch.setattr(ForwardInventoryDataSource, "sync_data", _sync_data)

    job = ForwardInventoryDataSource()
    result = job.run(
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        selected_models="devices,interfaces",
        profile_name="primary",
        dryrun=False,
        memory_profiling=True,
    )

    assert result == {"ok": True}
    assert captured["memory_profiling"] is True
    assert captured["dryrun"] is False
    assert captured["job_data"]["selected_models"] == "devices,interfaces"
    assert captured["job_data"]["profile_name"] == "primary"
    assert "dryrun" in captured["job_data"]


def test_ssot_data_source_dryrun_uses_bundled_contracts_and_persists_diff(monkeypatch):
    _require_jobs_module()
    _require_httpx()
    captured = {"writes": 0}

    def _client_factory(settings):
        return ForwardClient(settings, transport=_mock_transport())

    monkeypatch.setattr(
        jobs_module,
        "ForwardClient",
        _client_factory,
        raising=True,
    )

    job = ForwardInventoryDataSource()
    result = job.run(
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="snap-2",
        fetch_all=False,
        limit=1,
        selected_models="devices",
        dryrun=True,
    )

    assert result["write_execution"] == {}
    assert captured["writes"] == 0
    assert result["diff_summary"]["create"] == 2
    assert job.sync.summary["create"] == 2
    # sync.diff is the render-safe DiffSync shape ({model: {key: {"+"/"-"}}}), not
    # the rich custom diff_detail (which would crash the SSoT View Diff template).
    assert isinstance(job.sync.diff, dict)
    for slice_diff in job.sync.diff.values():
        for entry in slice_diff.values():
            assert set(entry).issubset({"+", "-"})
    # The rich detail is still available to operators via the support bundle.
    assert "diff_detail" in result["support_bundle"]["diagnostics"]
    assert result["configuration_status"]["profile_provided"] is False
    assert result["failure_classification"] == "clean"


def test_ssot_data_source_non_dryrun_applies_writes_and_persists_diff(monkeypatch):
    _require_jobs_module()
    _require_httpx()
    captured = {"writes": 0}

    def _fake_contrib_sync(**kwargs):
        captured["writes"] += 1
        captured["profile"] = kwargs.get("profile")
        captured["dryrun"] = kwargs.get("dryrun")
        return {
            "network": {
                "summary": {"created": 2, "updated": 0, "no-change": 0, "errors": 0},
                "configuration_status": {"profile_provided": True, "write_ready": True},
                "failure_classification": "clean",
            }
        }

    def _client_factory(settings):
        return ForwardClient(settings, transport=_mock_transport())

    monkeypatch.setattr(
        jobs_module,
        "ForwardClient",
        _client_factory,
        raising=True,
    )
    import forward_nautobot.integrations.forward.contrib_sync as contrib_module

    monkeypatch.setattr(contrib_module, "run_contrib_full_sync", _fake_contrib_sync, raising=True)

    job = ForwardInventoryDataSource()
    result = job.run(
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="snap-2",
        fetch_all=False,
        limit=1,
        selected_models="devices",
        dryrun=False,
        default_location_type_name="Building",
        default_location_status_name="Active",
        default_device_role_name="Access Switch",
        default_device_status_name="Active",
        profile_name="primary",
    )

    assert captured["writes"] == 1
    assert captured["profile"] is not None
    assert captured["dryrun"] is False
    assert result["write_execution"]["engine"] == "contrib"
    assert result["failure_classification"] == "clean"
    assert job.sync.summary["create"] == 2
    # sync.diff is the render-safe DiffSync shape ({model: {key: {"+"/"-"}}}), not
    # the rich custom diff_detail (which would crash the SSoT View Diff template).
    assert isinstance(job.sync.diff, dict)
    for slice_diff in job.sync.diff.values():
        for entry in slice_diff.values():
            assert set(entry).issubset({"+", "-"})
    # The rich detail is still available to operators via the support bundle.
    assert "diff_detail" in result["support_bundle"]["diagnostics"]
    assert result["profile_status"]["last_failure"] == ""  # clean run records no failure
    assert result["profile_status"]["last_support_bundle"] == "forward_devices.nqe"
    assert result["profile_status"]["last_query_reference"] == "forward_devices.nqe"
    assert result["profile_status"]["last_query_mode"] == "bundled_nqe_query_id_async"
    assert result["profile_status"]["last_snapshot_id"] == "snap-2"


def test_requested_model_mappings_are_deduplicated():
    from forward_nautobot.integrations.forward.registry import get_model_mappings

    mappings = get_model_mappings(["devices", "devices", "interfaces", "devices"])
    assert [mapping.slug for mapping in mappings] == ["devices", "interfaces"]


def test_failure_is_still_recorded_when_building_the_sdk_client_is_what_failed(monkeypatch):
    """Reading client.counters rebuilds the SDK client; that must not mask the real error."""
    _require_jobs_module()
    _require_httpx()
    from forward_nautobot.integrations.forward.exceptions import ForwardConfigurationError

    stored_profile = ForwardConnectionProfileRecord(
        name="primary",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="snap-2",
        enabled_models=("devices",),
        last_snapshot_id="snap-1",
        is_default=True,
    )
    saved = {}

    class _FakeManager:
        def all(self):
            return [SimpleNamespace(to_record=lambda: stored_profile)]

    class _BrokenClient:
        @property
        def counters(self):
            raise ForwardConfigurationError("cannot build the SDK client")

    class _BoomPlanner:
        def __init__(self, client, **_adapters):
            pass

        def run(self, request):
            raise ForwardConfigurationError("cannot build the SDK client")

    monkeypatch.setattr(
        jobs_module, "ForwardConnectionProfile", SimpleNamespace(objects=_FakeManager())
    )
    monkeypatch.setattr(
        jobs_module, "ForwardClient", lambda settings: _BrokenClient(), raising=True
    )
    monkeypatch.setattr(jobs_module, "ForwardIngestionPlanner", _BoomPlanner, raising=True)
    monkeypatch.setattr(
        jobs_module, "_save_profile_record", lambda prof: saved.setdefault("prof", prof)
    )

    with pytest.raises(ForwardConfigurationError, match="cannot build the SDK client"):
        jobs_module._run_ingestion_plan(
            dryrun=False,
            profile_name="primary",
            selected_models="",
            snapshot_id="snap-2",
            fetch_all=False,
            limit=1,
        )

    assert "prof" in saved, "the failure must still be recorded"
    assert "[configuration:" in saved["prof"].last_failure
