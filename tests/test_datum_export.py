"""Offline export: bundle contract, incremental diff, and the feature flag."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("diffsync")

from forward_nautobot.composition_root import export_datum_bundle as export_bundle  # noqa: E402
from forward_nautobot.integrations.datum import flag  # noqa: E402
from forward_nautobot.integrations.datum.adapters import (  # noqa: E402
    BundleTarget,
    DatumDevice,
    DatumInterface,
    DatumLocation,
    _ExportAdapter,
)
from forward_nautobot.integrations.datum.bundle import (  # noqa: E402
    BundleError,
    build_bundle,
    read_bundle,
    validate_bundle,
    write_bundle,
)


class FakeSource(_ExportAdapter):
    def __init__(self, devices=(), **kw):
        super().__init__(**kw)
        self._devices = devices

    def load(self):
        self.add(DatumLocation(name="dc1", location_type="site"))
        for name, serial in self._devices:
            self.add(DatumDevice(name=name, location="dc1", serial=serial, role="leaf"))
            self.add(DatumInterface(device=name, device_location="dc1", name="eth0"))


def _run(tmp_path, devices, **kw):
    path = str(tmp_path / "out.json")
    return path, export_bundle(path, source=FakeSource(devices), **kw)


def test_first_export_creates_everything_and_writes_a_valid_bundle(tmp_path):
    path, summary = _run(tmp_path, [("sw1", "A"), ("sw2", "B")])
    assert summary["create"] == 5  # 1 location, 2 devices, 2 interfaces
    bundle = read_bundle(path)
    assert bundle["counts"] == {"location": 1, "device": 2, "interface": 2, "rack": 0}


def test_second_export_is_incremental_and_deletions_propagate(tmp_path):
    path, _ = _run(tmp_path, [("sw1", "A"), ("sw2", "B")])
    _, summary = _run(tmp_path, [("sw1", "A2")])
    assert (summary["create"], summary["update"], summary["delete"]) == (0, 1, 2)
    devices = read_bundle(path)["records"]["device"]
    assert [(d["name"], d["serial"]) for d in devices] == [("sw1", "A2")]


def test_dry_run_reports_but_writes_nothing(tmp_path):
    path, summary = _run(tmp_path, [("sw1", "A")], dry_run=True)
    assert summary["create"] == 3 and summary["written"] is False
    assert not (tmp_path / "out.json").exists()


def test_bundle_edit_or_truncation_is_detected(tmp_path):
    path, _ = _run(tmp_path, [("sw1", "A")])
    data = json.loads(open(path).read())
    data["records"]["device"][0]["serial"] = "tampered"
    with pytest.raises(BundleError, match="sha256"):
        validate_bundle(data)


def test_unknown_kind_and_wrong_version_are_rejected():
    with pytest.raises(BundleError):
        build_bundle({"vlan": []}, source="nautobot")
    bundle = build_bundle({}, source="nautobot")
    bundle["schema_version"] = 99
    with pytest.raises(BundleError, match="unsupported"):
        validate_bundle(bundle)


def test_failed_write_leaves_the_previous_bundle_intact(tmp_path):
    path = str(tmp_path / "out.json")
    write_bundle(path, build_bundle({}, source="nautobot"))
    before = open(path).read()
    bad = build_bundle({}, source="nautobot")
    bad["counts"]["device"] = 7
    with pytest.raises(BundleError):
        write_bundle(path, bad)
    assert open(path).read() == before
    assert [p.name for p in tmp_path.iterdir()] == ["out.json"]  # no temp litter


def test_target_with_no_previous_file_is_empty(tmp_path):
    target = BundleTarget(path=str(tmp_path / "missing.json"))
    target.load()
    assert target.get_all("device") == []


def test_flag_defaults_off_and_requires_literal_true(monkeypatch):
    monkeypatch.setattr(flag, "_plugin_config", lambda: {})
    assert flag.datum_export_enabled() is False
    monkeypatch.setattr(flag, "_plugin_config", lambda: {"datum_export_enabled": "yes"})
    assert flag.datum_export_enabled() is False
    monkeypatch.setattr(flag, "_plugin_config", lambda: {"datum_export_enabled": True})
    assert flag.datum_export_enabled() is True


def test_command_refuses_when_flag_is_off(monkeypatch):
    pytest.importorskip("django")
    from django.core.management.base import CommandError

    from forward_nautobot.management.commands import datum_export

    monkeypatch.setattr(datum_export, "datum_export_enabled", lambda: False)
    with pytest.raises(CommandError, match="disabled"):
        datum_export.Command().handle(output="x.json", dry_run=False)


def test_bundle_carries_source_and_a_reader_ignores_unknown_kinds(tmp_path):
    bundle = build_bundle({}, source="nautobot", source_version="x")
    assert bundle["schema"] == "inventory-export" and bundle["source"] == "nautobot"
    import hashlib

    from forward_nautobot.integrations.datum.bundle import _canonical

    bundle["records"]["vlan"] = [{"vid": 1}]  # a kind this reader does not know
    bundle["counts"]["vlan"] = 1
    bundle["sha256"] = hashlib.sha256(_canonical(bundle["records"])).hexdigest()
    validate_bundle(bundle)
    with pytest.raises(BundleError, match="source"):
        build_bundle({}, source="elsewhere")


def test_checksum_ignores_generated_at():
    a = build_bundle({}, source="nautobot")
    b = dict(a, generated_at="2000-01-01T00:00:00+00:00")
    assert a["sha256"] == b["sha256"]
    validate_bundle(b)


def test_same_device_name_in_two_locations_is_two_devices(tmp_path):
    class Two(FakeSource):
        def load(self):
            super().load()
            self.add(DatumLocation(name="dc2", location_type="site"))
            self.add(DatumDevice(name="sw1", location="dc2"))

    path = str(tmp_path / "o.json")
    export_bundle(path, source=Two([("sw1", "A")]))
    assert read_bundle(path)["counts"]["device"] == 2


def test_duplicate_identity_keys_are_counted_and_refuse_the_export(tmp_path):
    from forward_nautobot.integrations.datum.adapters import (
        DuplicateIdentityError,
        NautobotExportSource,
    )

    class Dup(NautobotExportSource):
        def load(self):
            from collections import Counter

            self._duplicates = Counter()
            self._add(DatumDevice(name="sw1", location="dc1"))
            self._add(DatumDevice(name="sw1", location="dc1"))
            self._add(DatumDevice(name="sw1", location="dc1"))
            self._raise_if_duplicates()

    path = str(tmp_path / "o.json")
    with pytest.raises(DuplicateIdentityError, match="x3"):
        export_bundle(path, source=Dup())
    assert not (tmp_path / "o.json").exists()
