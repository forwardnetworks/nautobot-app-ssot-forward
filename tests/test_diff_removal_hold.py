"""Issue #18: a removal must only come from a full row set.

In diff mode the source holds only ADDED and MODIFIED rows, while contrib
reconciles the whole target table, so every unchanged object would be a
removal candidate. These tests come from the issue's scenarios, not from the
implementation.
"""

from __future__ import annotations

from dataclasses import replace
from importlib import import_module
from types import SimpleNamespace

import pytest

from forward_nautobot.integrations.forward.profile import build_sync_scope_fingerprint
from forward_nautobot.models import ForwardConnectionProfileRecord

try:
    from forward_nautobot.integrations.forward.client import ForwardClient

    from .test_client import _mock_transport
except ModuleNotFoundError:  # pragma: no cover - local shell without test deps
    ForwardClient = None
    _mock_transport = None


def _device(name: str, location: str = "Site A") -> dict:
    return {
        "name": name,
        "location": location,
        "vendor": "Vendor.PLACEHOLDER",
        "model": "MODEL-A",
        "platform": "PLACEHOLDER_OS",
    }


# Forward's full row set for the current snapshot: three devices, one moved.
FULL_ROWS = [_device("device-1", "Site B"), _device("device-2"), _device("device-3")]
# The same change as an NQE diff against the previous snapshot: only device-1.
DIFF_ROWS = [{"type": "updated", "before": _device("device-1"), "after": FULL_ROWS[0]}]


def _jobs():
    try:
        jobs = import_module("forward_nautobot.integrations.forward.jobs")
    except ModuleNotFoundError:  # pragma: no cover - environment without optional deps
        pytest.skip("Forward job tests require the full dependency set.")
    if ForwardClient is None or _mock_transport is None:
        pytest.skip("Forward job tests require the full dependency set.")
    return jobs


def _profile(delete_policy: str) -> ForwardConnectionProfileRecord:
    """A profile after a previous clean full run of the devices slice at snap-1."""
    return ForwardConnectionProfileRecord(
        name="primary",
        base_url="https://fwd.example",
        username="alice",
        password="secret",
        network_id="net-1",
        snapshot_id="snap-2",
        enabled_models=("devices",),
        sync_mode="network",
        default_location_type_name="Building",
        default_location_status_name="Active",
        default_device_role_name="Access Switch",
        default_device_status_name="Active",
        delete_policy=delete_policy,
        last_snapshot_id="snap-1",
        last_scope_fingerprint=build_sync_scope_fingerprint(
            model_names=("devices",),
            sync_mode="network",
            device_vendors=(),
            device_types=(),
            device_models=(),
            cloud_types=(),
            cloud_account_ids=(),
        ),
        is_default=True,
    )


def _wire(monkeypatch, jobs, profile, captured):
    import forward_nautobot.integrations.forward.contrib_sync as contrib_module

    class _FakeManager:
        def all(self):
            return [SimpleNamespace(to_record=lambda: profile)]

    def _diff(self, **kwargs):
        captured["diff_calls"] = captured.get("diff_calls", 0) + 1
        return [dict(row) for row in DIFF_ROWS]

    def _full(self, **kwargs):
        captured["full_calls"] = captured.get("full_calls", 0) + 1
        return [dict(row) for row in FULL_ROWS]

    def _contrib(**kwargs):
        captured["allow_delete"] = kwargs["allow_delete"]
        captured["device_names"] = {
            row.get("name") for row in kwargs["source_records"].get("devices", [])
        }
        return {"core": {"create": 0, "update": 1, "delete": 0}}

    monkeypatch.setattr(jobs, "ForwardConnectionProfile", SimpleNamespace(objects=_FakeManager()))
    monkeypatch.setattr(
        jobs, "ForwardClient", lambda settings: ForwardClient(settings, transport=_mock_transport())
    )
    monkeypatch.setattr(jobs, "_save_profile_record", lambda prof: prof)
    monkeypatch.setattr(
        ForwardClient,
        "get_snapshot_metrics",
        lambda self, _snapshot_id: {
            "snapshotState": "processed",
            "numCollectionFailureDevices": 0,
            "numProcessingFailureDevices": 0,
            "numCollectionFailureEndpoints": 0,
            "numProcessingFailureEndpoints": 0,
        },
    )
    monkeypatch.setattr(ForwardClient, "run_nqe_diff", _diff)
    monkeypatch.setattr(ForwardClient, "run_nqe_query", _full)
    monkeypatch.setattr(contrib_module, "run_contrib_full_sync", _contrib)


def _run(jobs):
    return jobs._run_ingestion_plan(
        dryrun=False,
        profile_name="primary",
        selected_models="",
        snapshot_id="snap-2",
        fetch_all=True,
        limit=1000,
    )


def test_unchanged_objects_are_not_offered_for_removal_when_deletes_are_on(monkeypatch):
    """Scenario: delete policy `delete`, a previous clean full run, one device
    changed. No unchanged device may reach contrib as a removal candidate."""
    jobs = _jobs()
    captured: dict = {}
    _wire(monkeypatch, jobs, _profile("delete"), captured)

    _run(jobs)

    assert "allow_delete" in captured, "the network write must run"
    if captured["allow_delete"]:
        # Removals are allowed only against Forward's full row set.
        assert captured["device_names"] == {"device-1", "device-2", "device-3"}


def test_deletes_on_reads_full_rows_instead_of_diffs(monkeypatch):
    """With deletes on, the network slices run a full query, so removals keep
    working in the steady state instead of being held for good."""
    jobs = _jobs()
    captured: dict = {}
    _wire(monkeypatch, jobs, _profile("delete"), captured)

    _result, plan, _write = _run(jobs)

    assert captured.get("diff_calls", 0) == 0
    assert captured.get("full_calls", 0) >= 1
    assert plan.write_plan.delta_mode is False
    assert captured["allow_delete"] is True
    assert captured["device_names"] == {"device-1", "device-2", "device-3"}


def test_deletes_off_keeps_using_diffs(monkeypatch):
    """Diffs stay the steady state when no removal can happen."""
    jobs = _jobs()
    captured: dict = {}
    _wire(monkeypatch, jobs, _profile("ignore"), captured)

    _result, plan, _write = _run(jobs)

    assert captured.get("diff_calls", 0) >= 1
    assert plan.write_plan.delta_mode is True
    assert captured["allow_delete"] is False


def test_a_diff_sourced_run_holds_every_removal_and_says_so(monkeypatch):
    """Safety net: whatever made the planner use diffs, a run whose network
    source came from nqe-diffs holds every removal, with the reason recorded."""
    jobs = _jobs()
    captured: dict = {}
    profile = _profile("delete")
    _wire(monkeypatch, jobs, profile, captured)
    real_planner = jobs.ForwardIngestionPlanner

    class _DiffPlanner(real_planner):
        """Plans as if deletes were off, so the slices come from diffs."""

        def run(self, request):
            return super().run(
                replace(request, connection_profile=replace(profile, delete_policy="ignore"))
            )

    monkeypatch.setattr(jobs, "ForwardIngestionPlanner", _DiffPlanner)

    result, plan, _write = _run(jobs)

    assert plan.write_plan.delta_mode is True
    assert captured["allow_delete"] is False
    assert plan.diff_detail["removal_hold"] == "diff_sourced"
    diagnostics = result["support_bundle"]["diagnostics"]
    assert diagnostics["diff_detail"]["removal_hold"] == "diff_sourced"


def test_a_full_run_removes_as_before(monkeypatch):
    """Scenario: a full (non-diff) run behaves as today: removals allowed and
    no hold recorded."""
    jobs = _jobs()
    captured: dict = {}
    profile = replace(_profile("delete"), last_snapshot_id="", last_scope_fingerprint="")
    _wire(monkeypatch, jobs, profile, captured)

    _result, plan, _write = _run(jobs)

    assert plan.write_plan.delta_mode is False
    assert captured["allow_delete"] is True
    assert not plan.diff_detail.get("removal_hold")


def test_a_failed_write_is_recorded_on_the_profile(monkeypatch):
    """A run that fails while writing must not leave the profile saying it succeeded."""
    import forward_nautobot.integrations.forward.contrib_sync as contrib_module

    jobs = _jobs()
    _wire(monkeypatch, jobs, _profile("ignore"), {})
    saved: list = []

    def _boom(**_kwargs):
        raise RuntimeError("write exploded")

    monkeypatch.setattr(jobs, "_save_profile_record", saved.append)
    monkeypatch.setattr(contrib_module, "run_contrib_full_sync", _boom)

    with pytest.raises(RuntimeError, match="write exploded"):
        _run(jobs)

    assert saved, "the failure must be recorded"
    assert "write exploded" in saved[-1].last_failure
    assert saved[-1].last_snapshot_id == "snap-1"


def test_a_failing_failure_record_does_not_replace_the_sync_error(monkeypatch):
    """The operator must see why the sync failed even if recording that also fails."""
    import forward_nautobot.integrations.forward.contrib_sync as contrib_module

    jobs = _jobs()
    _wire(monkeypatch, jobs, _profile("ignore"), {})

    def _boom(**_kwargs):
        raise RuntimeError("write exploded")

    def _save_fails(_record):
        raise OSError("database went away")

    monkeypatch.setattr(jobs, "_save_profile_record", _save_fails)
    monkeypatch.setattr(contrib_module, "run_contrib_full_sync", _boom)

    with pytest.raises(RuntimeError, match="write exploded"):
        _run(jobs)
