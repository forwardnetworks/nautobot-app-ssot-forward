from __future__ import annotations

import forward_nautobot.integrations.forward.adapters as adapters
from forward_nautobot.integrations.forward.models import ForwardConnectionSettings
from forward_nautobot.integrations.forward.profile import build_sync_scope_fingerprint
from forward_nautobot.models import ForwardConnectionProfileRecord

try:
    from forward_nautobot.composition_root import sync_adapters
    from forward_nautobot.integrations.forward.adapters import NautobotTargetAdapter
    from forward_nautobot.integrations.forward.client import ForwardClient
    from forward_nautobot.integrations.forward.planner import (
        ForwardDeviceScope,
        ForwardIngestionPlanner,
        ForwardIngestionRequest,
    )

    from .test_client import _mock_transport
except ModuleNotFoundError:  # pragma: no cover - local shell without test deps
    ForwardClient = None
    NautobotTargetAdapter = None
    ForwardIngestionPlanner = None
    ForwardIngestionRequest = None
    ForwardDeviceScope = None
    _mock_transport = None


def _require_planner():
    if (
        ForwardClient is None
        or NautobotTargetAdapter is None
        or ForwardIngestionPlanner is None
        or ForwardIngestionRequest is None
        or _mock_transport is None
    ):
        import pytest

        pytest.skip("Forward planner tests require the full dependency set.")


def _scope_fingerprint(
    *model_names: str,
    sync_mode: str = "network",
    device_vendors: tuple[str, ...] = (),
    device_types: tuple[str, ...] = (),
    device_models: tuple[str, ...] = (),
    cloud_types: tuple[str, ...] = (),
    cloud_account_ids: tuple[str, ...] = (),
) -> str:
    return build_sync_scope_fingerprint(
        model_names=model_names,
        sync_mode=sync_mode,
        device_vendors=device_vendors,
        device_types=device_types,
        device_models=device_models,
        cloud_types=cloud_types,
        cloud_account_ids=cloud_account_ids,
    )


def test_cloud_only_planner_skips_all_network_queries(monkeypatch):
    _require_planner()

    monkeypatch.setattr(ForwardClient, "resolve_snapshot_id", lambda self, *args: "snap-cloud")
    monkeypatch.setattr(
        ForwardClient,
        "get_snapshot_metrics",
        lambda self, snapshot_id: {
            "numCollectionFailureDevices": 0,
            "numProcessingFailureDevices": 0,
            "numCollectionFailureEndpoints": 0,
            "numProcessingFailureEndpoints": 0,
        },
    )
    monkeypatch.setattr(
        ForwardClient,
        "get_nqe_repository_query_index",
        lambda self, **kwargs: (_ for _ in ()).throw(
            AssertionError("cloud-only network planning must not warm network queries")
        ),
    )
    monkeypatch.setattr(
        ForwardClient,
        "run_nqe_query",
        lambda self, **kwargs: (_ for _ in ()).throw(
            AssertionError("cloud-only network planning must not execute network NQE")
        ),
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    plan = ForwardIngestionPlanner(client, adapters=sync_adapters()).run(
        ForwardIngestionRequest(
            connection=client.settings,
            sync_mode="cloud",
            cloud_account_ids=("account-1",),
        )
    )

    assert plan.source_summary == {"model_counts": {}, "model_slugs": []}
    assert plan.target_summary["model_slugs"] == []
    assert plan.reports == ()
    assert plan.diff_detail["current_snapshot_id"] == "snap-cloud"
    assert plan.write_plan.filtered_scope is True


def test_planner_syncs_rows_with_diffsync():
    _require_planner()
    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("devices",),
            fetch_all=False,
            limit=2,
        )
    )

    assert plan.source.count("devices") == 2
    assert plan.target.count("devices") == 0
    assert plan.write_summary["create"] == 2
    assert plan.diff_summary["create"] == 2
    assert plan.reports[0].query_reference == "forward_devices.nqe"
    assert plan.reports[0].query_contract_version == "v2"
    assert plan.source_summary["model_counts"]["devices"] == 2
    assert plan.target_summary["planned_counts"]["devices"] == 0
    assert plan.write_plan.slice_policies["devices"]["missing_row_policy"] == "mark_inactive"


def test_planner_loads_existing_target_state_before_diff(monkeypatch):
    _require_planner()
    location = adapters.ForwardLocation(name="SITE-ALPHA", city="Austin", country="US")

    class _FakeManager:
        def all(self):
            return [location]

    class _FakeApps:
        def __init__(self, models):
            self.models = models

        def get_model(self, app_label, model_name):
            return self.models[(app_label, model_name)]

    models = {
        ("dcim", "location"): type("LocationModel", (), {"objects": _FakeManager()}),
    }
    monkeypatch.setattr(adapters, "django_apps", _FakeApps(models))

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    rows = [
        {
            "name": "SITE-ALPHA",
            "city": "Austin",
            "country": "US",
        }
    ]
    monkeypatch.setattr(
        ForwardClient,
        "run_nqe_query",
        lambda self, **_kwargs: rows,
    )

    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("locations",),
            fetch_all=False,
            limit=1,
        )
    )

    assert plan.target_summary["loaded_counts"]["locations"] == 1
    assert plan.target.count("locations") == 1


def test_planner_uses_diff_rows_for_query_id_backed_slices(monkeypatch):
    _require_planner()
    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())

    diff_rows = [
        {
            "type": "updated",
            "before": {
                "name": "device-1",
                "location": "Site A",
                "vendor": "Vendor.CISCO",
                "model": "N9K",
                "platform": "CISCO_NXOS",
            },
            "after": {
                "name": "device-1",
                "location": "Site B",
                "vendor": "Vendor.CISCO",
                "model": "N9K",
                "platform": "CISCO_NXOS",
            },
        },
        {
            "type": "deleted",
            "before": {
                "name": "device-2",
                "location": "Site B",
                "vendor": "Vendor.CISCO",
                "model": "N9K",
                "platform": "CISCO_NXOS",
            },
            "after": {},
        },
    ]

    def _run_nqe_diff(self, **kwargs):
        assert kwargs["before_snapshot_id"] == "snap-1"
        assert kwargs["after_snapshot_id"] == "snap-2"
        assert kwargs["query_id"] == "query-123"
        return diff_rows

    def _run_nqe_query(self, **kwargs):
        raise AssertionError("run_nqe_query should not be used when diff mode is available")

    monkeypatch.setattr(ForwardClient, "run_nqe_diff", _run_nqe_diff)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _run_nqe_query)

    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("devices",),
            fetch_all=False,
            limit=2,
            connection_profile=ForwardConnectionProfileRecord(
                name="primary",
                network_id="net-1",
                last_snapshot_id="snap-1",
                last_scope_fingerprint=_scope_fingerprint("devices"),
            ),
        )
    )

    assert plan.reports[0].query_mode == "bundled_nqe_query_id_diff"
    assert plan.write_plan.delta_mode is True
    assert plan.write_plan.delta_models == ("devices",)
    assert plan.write_summary["update"] == 1
    assert plan.write_summary["deleted"] == 1
    assert [operation.action for operation in plan.write_plan.operations] == [
        "update",
        "delete",
    ]
    assert plan.diff_detail["mode"] == "delta"
    assert plan.diff_detail["slices"]["devices"]["mode"] == "delta"


def test_planner_suppresses_diff_deletes_for_incomplete_snapshot(monkeypatch):
    _require_planner()
    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    snapshot_metrics = {
        "snapshotState": "processed",
        "numCollectionFailureDevices": 1,
        "numProcessingFailureDevices": 0,
        "numCollectionFailureEndpoints": 0,
        "numProcessingFailureEndpoints": 0,
    }
    monkeypatch.setattr(
        ForwardClient,
        "get_snapshot_metrics",
        lambda self, _snapshot_id: snapshot_metrics,
    )
    monkeypatch.setattr(
        ForwardClient,
        "run_nqe_diff",
        lambda self, **_kwargs: [
            {
                "type": "updated",
                "before": {
                    "name": "device-1",
                    "location": "Site A",
                    "vendor": "Vendor.PLACEHOLDER",
                    "model": "MODEL-A",
                    "platform": "PLACEHOLDER_OS",
                },
                "after": {
                    "name": "device-1",
                    "location": "Site B",
                    "vendor": "Vendor.PLACEHOLDER",
                    "model": "MODEL-A",
                    "platform": "PLACEHOLDER_OS",
                },
            },
            {
                "type": "deleted",
                "before": {
                    "name": "device-2",
                    "location": "Site B",
                    "vendor": "Vendor.PLACEHOLDER",
                    "model": "MODEL-A",
                    "platform": "PLACEHOLDER_OS",
                },
                "after": {},
            },
        ],
    )

    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("devices",),
            fetch_all=False,
            limit=2,
            connection_profile=ForwardConnectionProfileRecord(
                name="primary",
                network_id="net-1",
                last_snapshot_id="snap-1",
                last_scope_fingerprint=_scope_fingerprint("devices"),
            ),
        )
    )

    assert [operation.action for operation in plan.write_plan.operations] == ["update"]
    assert plan.write_summary["destructive_suppressed"] == 1
    assert plan.configuration_status["destructive_reconciliation_enabled"] is False
    assert plan.configuration_status["missing_reconciliation_enabled"] is False
    assert plan.configuration_status["snapshot_completeness"]["status"] == "incomplete"
    assert plan.reports[0].snapshot_metrics == snapshot_metrics
    assert plan.diff_detail["slices"]["devices"]["rows"][1]["action"] == (
        "incomplete-snapshot-delete-suppressed"
    )


def test_planner_uses_unparameterized_saved_queries_for_dependent_slices(monkeypatch):
    _require_planner()
    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    calls: list[tuple[str, dict[str, object]]] = []

    def _resolve_query_spec(self, query_spec):
        reference = query_spec.reference
        if reference.endswith("/forward_locations"):
            return query_spec.with_query_id("query-locations", "commit-abc")
        if reference.endswith("/forward_devices"):
            return query_spec.with_query_id("query-devices", "commit-abc")
        if reference.endswith("/forward_interfaces"):
            return query_spec.with_query_id("query-interfaces", "commit-abc")
        raise AssertionError(f"unexpected query reference: {reference}")

    def _run_nqe_query(self, **kwargs):
        query_spec = kwargs["query_spec"]
        calls.append((query_spec.reference, dict(query_spec.parameters)))
        if query_spec.reference.endswith("/forward_locations"):
            return [
                {
                    "name": "SITE-ALPHA",
                    "city": "Austin",
                    "country": "US",
                }
            ]
        if query_spec.reference.endswith("/forward_devices"):
            assert query_spec.parameters == {}
            return [
                {
                    "name": "device-1",
                    "location": "SITE-ALPHA",
                    "vendor": "Vendor.CISCO",
                    "model": "N9K",
                    "platform": "CISCO_NXOS",
                }
            ]
        if query_spec.reference.endswith("/forward_interfaces"):
            assert query_spec.parameters == {}
            return [
                {
                    "device": "device-1",
                    "name": "eth0",
                    "type": "1000base-t",
                    "lag": "",
                    "mode": "",
                    "untagged_vlan": None,
                    "enabled": True,
                    "mtu": 1500,
                    "description": "",
                    "speed": 1000000000,
                }
            ]
        raise AssertionError(f"unexpected query reference: {query_spec.reference}")

    monkeypatch.setattr(ForwardClient, "resolve_query_spec", _resolve_query_spec)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _run_nqe_query)
    monkeypatch.setattr(
        ForwardClient,
        "resolve_snapshot_id",
        lambda self, network_id, snapshot_id: "snap-2",
    )

    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("locations", "devices", "interfaces"),
            fetch_all=False,
            limit=1,
        )
    )

    assert plan.reports[0].query_reference == "forward_locations.nqe"
    assert calls and all(parameters == {} for _reference, parameters in calls)


def test_planner_uses_unparameterized_saved_queries_for_core_dependencies(monkeypatch):
    _require_planner()
    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    calls: list[tuple[str, dict[str, object]]] = []

    def _resolve_query_spec(self, query_spec):
        reference = query_spec.reference
        if reference.endswith("/forward_locations"):
            return query_spec.with_query_id("query-locations", "commit-abc")
        if reference.endswith("/forward_platforms"):
            return query_spec.with_query_id("query-platforms", "commit-abc")
        if reference.endswith("/forward_device_types"):
            return query_spec.with_query_id("query-device-types", "commit-abc")
        if reference.endswith("/forward_devices"):
            return query_spec.with_query_id("query-devices", "commit-abc")
        raise AssertionError(f"unexpected query reference: {reference}")

    def _run_nqe_query(self, **kwargs):
        query_spec = kwargs["query_spec"]
        calls.append((query_spec.reference, dict(query_spec.parameters)))
        if query_spec.reference.endswith("/forward_locations"):
            return [
                {
                    "name": "SITE-ALPHA",
                    "city": "Austin",
                    "country": "US",
                }
            ]
        if query_spec.reference.endswith("/forward_platforms"):
            assert query_spec.parameters == {}
            return [
                {
                    "name": "CISCO_NXOS",
                    "manufacturer": "Cisco",
                }
            ]
        if query_spec.reference.endswith("/forward_device_types"):
            assert query_spec.parameters == {}
            return [
                {
                    "manufacturer": "Cisco",
                    "name": "NX-9000",
                    "color": "9e9e9e",
                }
            ]
        if query_spec.reference.endswith("/forward_devices"):
            assert query_spec.parameters == {}
            return [
                {
                    "name": "device-1",
                    "location": "SITE-ALPHA",
                    "vendor": "Vendor.CISCO",
                    "model": "N9K",
                    "platform": "CISCO_NXOS",
                }
            ]
        raise AssertionError(f"unexpected query reference: {query_spec.reference}")

    monkeypatch.setattr(ForwardClient, "resolve_query_spec", _resolve_query_spec)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _run_nqe_query)
    monkeypatch.setattr(
        ForwardClient,
        "resolve_snapshot_id",
        lambda self, network_id, snapshot_id: "snap-2",
    )

    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("locations", "platforms", "device_types", "devices"),
            fetch_all=False,
            limit=1,
        )
    )

    assert [report.query_reference for report in plan.reports] == [
        "forward_locations.nqe",
        "forward_platforms.nqe",
        "forward_device_types.nqe",
        "forward_devices.nqe",
    ]
    assert calls and all(parameters == {} for _reference, parameters in calls)


def test_planner_reuses_loaded_target_state_for_each_slice(monkeypatch):
    _require_planner()
    load_calls = {"count": 0}
    run_calls = {"count": 0}
    original_load = NautobotTargetAdapter.load

    def _tracked_load(self):
        load_calls["count"] += 1
        return original_load(self)

    def _resolve_query_spec(self, query_spec):
        return query_spec.with_query_id("query-123", "commit-abc")

    def _run_nqe_query(self, **kwargs):
        run_calls["count"] += 1
        if run_calls["count"] == 1:
            return [
                {
                    "name": "SITE-ALPHA",
                    "city": "Austin",
                    "country": "US",
                }
            ]
        if run_calls["count"] == 2:
            return [
                {
                    "name": "device-1",
                    "location": "SITE-ALPHA",
                    "vendor": "Vendor.CISCO",
                    "model": "N9K",
                    "platform": "CISCO_NXOS",
                }
            ]
        raise AssertionError(f"unexpected query call: {run_calls['count']}")

    monkeypatch.setattr(NautobotTargetAdapter, "load", _tracked_load)
    monkeypatch.setattr(ForwardClient, "resolve_query_spec", _resolve_query_spec)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _run_nqe_query)
    monkeypatch.setattr(
        adapters.ForwardSourceAdapter,
        "sync_to",
        lambda self, target: (_ for _ in ()).throw(
            AssertionError("sync_to should not be used in the full-plan path")
        ),
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("locations", "devices"),
            fetch_all=False,
            limit=1,
        )
    )

    assert load_calls["count"] == 1
    assert plan.write_summary["create"] == 2
    assert plan.source.count("locations") == 1
    assert plan.source.count("devices") == 1


def test_planner_skips_nqe_when_snapshot_unchanged(monkeypatch):
    _require_planner()

    nqe_call_count = {"count": 0}

    def _resolve_snapshot(self, network_id, snapshot_id):
        return "snap-2"

    def _should_not_query(self, **kwargs):
        nqe_call_count["count"] += 1
        raise AssertionError("NQE must not be called when snapshot is unchanged")

    monkeypatch.setattr(ForwardClient, "resolve_snapshot_id", _resolve_snapshot)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _should_not_query)
    monkeypatch.setattr(ForwardClient, "run_nqe_diff", _should_not_query)
    monkeypatch.setattr(
        ForwardClient,
        "get_nqe_repository_query_index",
        lambda self, **kwargs: {"by_path": {}},
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("devices",),
            fetch_all=False,
            connection_profile=ForwardConnectionProfileRecord(
                name="primary",
                network_id="net-1",
                last_snapshot_id="snap-2",
                last_scope_fingerprint=_scope_fingerprint("devices"),
            ),
        )
    )

    assert nqe_call_count["count"] == 0
    assert plan.reports == ()
    assert plan.diff_detail["skipped"] is True
    assert plan.diff_detail["current_snapshot_id"] == "snap-2"
    assert plan.diff_detail["baseline_snapshot_id"] == "snap-2"


def test_planner_omits_sort_keys_for_saved_query_compatibility(monkeypatch):
    """Planner leaves ordering to primary-keyed saved queries and NQE diffs."""
    _require_planner()
    captured_sort_keys: list = []

    def _resolve_snapshot(self, network_id, snapshot_id):
        return "snap-99"

    def _mock_run_nqe(self, *, query_spec, **kwargs):
        captured_sort_keys.extend(query_spec.sort_keys)
        return []

    monkeypatch.setattr(ForwardClient, "resolve_snapshot_id", _resolve_snapshot)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _mock_run_nqe)
    monkeypatch.setattr(ForwardClient, "run_nqe_diff", _mock_run_nqe)
    monkeypatch.setattr(
        ForwardClient,
        "resolve_query_spec",
        lambda self, qs: qs,
    )
    monkeypatch.setattr(
        ForwardClient,
        "get_nqe_repository_query_index",
        lambda self, **kwargs: {"by_path": {}},
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        )
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    plan = planner.run(
        ForwardIngestionRequest(
            connection=ForwardConnectionSettings(
                base_url="https://fwd.example",
                username="alice",
                password="secret",
                network_id="net-1",
            ),
            model_names=("locations",),
            fetch_all=False,
        )
    )
    assert plan is not None
    assert captured_sort_keys == []


def test_planner_diff_error_is_attributed_without_full_query_fallback(monkeypatch):
    """Diff failures must be attributed and must not silently refetch full rows."""
    _require_planner()
    import pytest

    from forward_nautobot.integrations.forward.exceptions import ForwardClientError

    def _resolve_snapshot(self, network_id, snapshot_id):
        return "snap-new"

    def _mock_run_nqe(self, *, query_spec, **kwargs):
        raise AssertionError("run_nqe_query should not be used as a diff fallback")

    def _mock_run_diff(*args, **kwargs):
        raise ForwardClientError("diff-unavailable")

    def _mock_resolve_query_spec(self, qs):
        return qs.with_query_id("q-123", "commit-abc")

    monkeypatch.setattr(ForwardClient, "resolve_snapshot_id", _resolve_snapshot)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _mock_run_nqe)
    monkeypatch.setattr(ForwardClient, "run_nqe_diff", _mock_run_diff)
    monkeypatch.setattr(ForwardClient, "resolve_query_spec", _mock_resolve_query_spec)
    monkeypatch.setattr(
        ForwardClient,
        "get_nqe_repository_query_index",
        lambda self, **kwargs: {"by_path": {}},
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        )
    )
    planner = ForwardIngestionPlanner(client, adapters=sync_adapters())
    with pytest.raises(ForwardClientError, match="slice 'locations'.*diff-unavailable"):
        planner.run(
            ForwardIngestionRequest(
                connection=ForwardConnectionSettings(
                    base_url="https://fwd.example",
                    username="alice",
                    password="secret",
                    network_id="net-1",
                ),
                model_names=("locations",),
                fetch_all=False,
                connection_profile=ForwardConnectionProfileRecord(
                    name="primary",
                    network_id="net-1",
                    last_snapshot_id="snap-old",
                    last_scope_fingerprint=_scope_fingerprint("locations"),
                ),
            )
        )


def test_planner_applies_device_scope_to_direct_and_shared_rows():
    _require_planner()
    from forward_nautobot.integrations.forward.registry import get_model_mapping

    request = ForwardIngestionRequest(
        connection=ForwardConnectionSettings(
            base_url="https://fwd.example",
            network_id="net-1",
        ),
        model_names=("devices", "interfaces"),
        device_vendors=("EXAMPLE",),
        device_types=("ROUTER",),
        device_models=("MODEL-A",),
    )

    scope = ForwardDeviceScope.from_device_rows(
        [
            {
                "name": "device-1",
                "vendor": "Vendor.EXAMPLE",
                "device_type": "DeviceType.ROUTER",
                "model": "MODEL-A",
            },
            {
                "name": "device-2",
                "vendor": "Vendor.OTHER",
                "device_type": "DeviceType.SWITCH",
                "model": "MODEL-B",
            },
        ],
        request,
    )
    direct_rows, direct_excluded = ForwardIngestionPlanner._filter_rows_for_scope(
        mapping=get_model_mapping("interfaces"),
        rows=[{"device": "device-1"}, {"device": "device-2"}],
        is_diff=False,
        scope=scope,
    )
    shared_rows, shared_excluded = ForwardIngestionPlanner._filter_rows_for_scope(
        mapping=get_model_mapping("vrfs"),
        rows=[
            {"name": "in-scope", "scope_devices": ["device-1", "device-2"]},
            {"name": "out-of-scope", "scope_devices": ["device-2"]},
        ],
        is_diff=False,
        scope=scope,
    )

    assert direct_rows == [{"device": "device-1"}]
    assert direct_excluded == 1
    assert [row["name"] for row in shared_rows] == ["in-scope"]
    assert shared_excluded == 1

    prefix_rows, prefix_excluded = ForwardIngestionPlanner._filter_rows_for_scope(
        mapping=get_model_mapping("ipv4_prefixes"),
        rows=[{"prefix": "192.0.2.0/24", "vrf": "example"}],
        is_diff=False,
        scope=scope,
    )
    assert prefix_rows == []
    assert prefix_excluded == 1


def test_planner_filter_change_forces_async_full_query_even_on_same_snapshot(monkeypatch):
    _require_planner()
    calls = {"full": 0, "diff": 0}

    monkeypatch.setattr(
        ForwardClient,
        "resolve_snapshot_id",
        lambda self, network_id, snapshot_id: "snap-1",
    )
    monkeypatch.setattr(
        ForwardClient,
        "resolve_query_spec",
        lambda self, query_spec: query_spec.with_query_id("query-123", "commit-abc"),
    )

    def _run_full(self, **kwargs):
        calls["full"] += 1
        assert kwargs["query_spec"].parameters == {}
        return [
            {
                "name": "device-1",
                "location": "SITE-ALPHA",
                "vendor": "Vendor.EXAMPLE",
                "device_type": "DeviceType.ROUTER",
                "model": "MODEL-A",
                "platform": "EXAMPLE_OS",
            }
        ]

    def _run_diff(self, **kwargs):
        calls["diff"] += 1
        return []

    monkeypatch.setattr(ForwardClient, "run_nqe_query", _run_full)
    monkeypatch.setattr(ForwardClient, "run_nqe_diff", _run_diff)

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    plan = ForwardIngestionPlanner(client, adapters=sync_adapters()).run(
        ForwardIngestionRequest(
            connection=client.settings,
            model_names=("devices",),
            fetch_all=False,
            device_vendors=("EXAMPLE",),
            connection_profile=ForwardConnectionProfileRecord(
                name="primary",
                network_id="net-1",
                last_snapshot_id="snap-1",
                last_scope_fingerprint=_scope_fingerprint("devices"),
            ),
        )
    )

    assert calls == {"full": 2, "diff": 0}
    assert plan.reports[0].query_mode == "bundled_nqe_query_id_async"
    assert plan.diff_detail["scope_changed"] is True
    assert plan.diff_detail["filtered_scope"] is True


def test_planner_suppresses_filtered_diff_deletes(monkeypatch):
    _require_planner()
    selected_vendor = ("EXAMPLE",)

    monkeypatch.setattr(
        ForwardClient,
        "resolve_snapshot_id",
        lambda self, network_id, snapshot_id: "snap-new",
    )
    monkeypatch.setattr(
        ForwardClient,
        "resolve_query_spec",
        lambda self, query_spec: query_spec.with_query_id("query-123", "commit-abc"),
    )
    monkeypatch.setattr(
        ForwardClient,
        "run_nqe_query",
        lambda self, **kwargs: [
            {
                "name": "device-1",
                "location": "SITE-ALPHA",
                "vendor": "Vendor.EXAMPLE",
                "device_type": "DeviceType.ROUTER",
                "model": "MODEL-A",
                "platform": "EXAMPLE_OS",
            }
        ],
    )
    monkeypatch.setattr(
        ForwardClient,
        "run_nqe_diff",
        lambda self, **kwargs: [
            {
                "type": "deleted",
                "before": {
                    "name": "device-1",
                    "location": "SITE-ALPHA",
                    "vendor": "Vendor.EXAMPLE",
                    "model": "MODEL-A",
                    "platform": "EXAMPLE_OS",
                },
                "after": {},
            }
        ],
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    plan = ForwardIngestionPlanner(client, adapters=sync_adapters()).run(
        ForwardIngestionRequest(
            connection=client.settings,
            model_names=("devices",),
            fetch_all=False,
            device_vendors=selected_vendor,
            connection_profile=ForwardConnectionProfileRecord(
                name="primary",
                network_id="net-1",
                last_snapshot_id="snap-old",
                last_scope_fingerprint=_scope_fingerprint(
                    "devices", device_vendors=selected_vendor
                ),
            ),
        )
    )

    assert plan.write_plan.operations == ()
    assert plan.write_plan.filtered_scope is True
    assert plan.write_summary["filtered_out"] == 1
    assert plan.diff_detail["slices"]["devices"]["rows"][0]["action"] == (
        "filtered-delete-suppressed"
    )


def test_planner_falls_back_to_bundled_inline_async_when_query_is_unpublished(monkeypatch):
    _require_planner()
    from forward_nautobot.integrations.forward.exceptions import ForwardClientError

    monkeypatch.setattr(
        ForwardClient,
        "resolve_snapshot_id",
        lambda self, network_id, snapshot_id: "snap-1",
    )
    monkeypatch.setattr(
        ForwardClient,
        "resolve_query_spec",
        lambda self, query_spec: (_ for _ in ()).throw(
            ForwardClientError("query path was not found")
        ),
    )

    def _run_inline(self, **kwargs):
        query_spec = kwargs["query_spec"]
        assert query_spec.execution_mode == "query"
        assert "@contract-version v2" in query_spec.query_text
        assert query_spec.parameters == {}
        return [{"name": "SITE-A", "city": "Example City", "country": "United States"}]

    monkeypatch.setattr(ForwardClient, "run_nqe_query", _run_inline)
    monkeypatch.setattr(
        ForwardClient,
        "run_nqe_diff",
        lambda self, **kwargs: (_ for _ in ()).throw(
            AssertionError("inline query text cannot use NQE diffs")
        ),
    )

    client = ForwardClient(
        ForwardConnectionSettings(
            base_url="https://fwd.example",
            username="alice",
            password="secret",
            network_id="net-1",
        ),
        transport=_mock_transport(),
    )
    plan = ForwardIngestionPlanner(client, adapters=sync_adapters()).run(
        ForwardIngestionRequest(
            connection=client.settings,
            model_names=("locations",),
            fetch_all=False,
        )
    )

    assert plan.reports[0].query_mode == "bundled_nqe_inline_async"
    assert plan.reports[0].row_count == 1
    assert "<inline query>" == plan.diff_detail["slices"]["locations"]["resolved_query_reference"]
    assert any("diffs are disabled" in note for note in plan.reports[0].notes)


def test_compute_tiers_detects_query_parameter_cycle():
    _require_planner()
    from forward_nautobot.integrations.forward.exceptions import ForwardConfigurationError
    from forward_nautobot.integrations.forward.registry import ForwardModelMapping

    a = ForwardModelMapping(
        slug="a",
        forward_query_file="a.nqe",
        description="",
        query_parameters={"x": ("b",)},
    )
    b = ForwardModelMapping(
        slug="b",
        forward_query_file="b.nqe",
        description="",
        query_parameters={"y": ("a",)},
    )
    import pytest

    with pytest.raises(ForwardConfigurationError, match="cycle"):
        ForwardIngestionPlanner._compute_tiers((a, b))


def test_compute_tiers_levels_default_slices():
    _require_planner()
    from forward_nautobot.integrations.forward.registry import get_model_mappings

    mappings = get_model_mappings(("locations", "platforms", "device_types", "devices"))
    tiers = ForwardIngestionPlanner._compute_tiers(mappings)
    slugs_by_tier = [{m.slug for m in tier} for tier in tiers]
    # Query dependencies are now encoded in rows, so independent prerequisites share a tier.
    assert slugs_by_tier[0] == {"locations", "platforms", "device_types"}
    assert "devices" in slugs_by_tier[-1]


def test_slice_fetch_error_attributes_slice_and_query():
    """A fetch failure is re-raised naming the failing slice + Forward query so the
    operator sees what broke, not a bare transport error."""
    _require_planner()
    from types import SimpleNamespace

    from forward_nautobot.integrations.forward.exceptions import ForwardClientError

    mapping = SimpleNamespace(slug="devices", forward_query_file="forward_devices.nqe")
    err = ForwardIngestionPlanner._slice_fetch_error(mapping, ForwardClientError("HTTP 500: boom"))
    assert isinstance(err, ForwardClientError)
    message = str(err)
    assert "devices" in message
    assert "forward_devices.nqe" in message
    assert "boom" in message


def test_slice_fetch_error_keeps_the_sdk_failure_details():
    """Attribution rewrites the message but must not erase why Forward failed."""
    from forward_nautobot.integrations.forward.exceptions import ForwardClientError
    from forward_nautobot.integrations.forward.planner import ForwardIngestionPlanner
    from forward_nautobot.integrations.forward.registry import get_model_mapping

    original = ForwardClientError("execution failed")
    original.outcome = "SYSTEM_ERROR"
    original.attempts = 3
    original.detail = {"message": "boom"}
    original.reason = "EXECUTION"

    err = ForwardIngestionPlanner._slice_fetch_error(get_model_mapping("devices"), original)

    assert (err.outcome, err.attempts, err.detail, err.reason) == (
        "SYSTEM_ERROR",
        3,
        {"message": "boom"},
        "EXECUTION",
    )
