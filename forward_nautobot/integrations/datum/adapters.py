"""DiffSync adapters: Nautobot is the source, the bundle file is the target.

Diffing against the previous bundle is what makes the sync export incremental and
lets SSoT show create/update/delete counts for it like any other target.
"""

from __future__ import annotations

import os
from collections import Counter

from diffsync import Adapter, DiffSyncModel
from diffsync.exceptions import ObjectAlreadyExists

from .bundle import KINDS, build_bundle, read_bundle, write_bundle


class DatumLocation(DiffSyncModel):
    _modelname = "location"
    _identifiers = ("location_type", "name", "parent")
    _attributes = ()
    location_type: str
    name: str
    parent: str = ""


class DatumRack(DiffSyncModel):
    _modelname = "rack"
    _identifiers = ("name", "location")
    _attributes = ("status", "u_height")
    name: str
    location: str = ""
    status: str = ""
    u_height: int = 42


class DatumDevice(DiffSyncModel):
    _modelname = "device"
    _identifiers = ("name", "location")
    _attributes = (
        "serial",
        "status",
        "role",
        "device_type",
        "manufacturer",
        "platform",
        "rack",
        "position",
        "face",
    )
    name: str
    location: str = ""
    serial: str = ""
    status: str = ""
    role: str = ""
    device_type: str = ""
    manufacturer: str = ""
    platform: str = ""
    rack: str = ""
    position: str = ""
    face: str = ""


class DatumInterface(DiffSyncModel):
    _modelname = "interface"
    _identifiers = ("device", "device_location", "name")
    _attributes = ("type", "enabled", "mac_address", "description")
    device: str
    device_location: str = ""
    name: str
    type: str = ""
    enabled: bool = True
    mac_address: str = ""
    description: str = ""


MODELS = {
    "location": DatumLocation,
    "rack": DatumRack,
    "device": DatumDevice,
    "interface": DatumInterface,
}


class _ExportAdapter(Adapter):
    location = DatumLocation
    device = DatumDevice
    interface = DatumInterface
    rack = DatumRack
    top_level = list(KINDS)

    def __init__(self, *args, job=None, sync=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.job = job
        self.sync = sync


def _nautobot_version() -> str:
    try:
        from nautobot import __version__

        return str(__version__)
    except Exception:
        return ""


class DuplicateIdentityError(ValueError):
    """Two source rows share an identity key; the bundle must stay unique by identity."""


class NautobotExportSource(_ExportAdapter):
    """Reads the Nautobot tables (read-only)."""

    def _add(self, obj):
        try:
            self.add(obj)
        except ObjectAlreadyExists:
            self._duplicates[(obj.get_type(), obj.get_unique_id())] += 1

    def load(self):
        self._duplicates = Counter()
        from django.utils.text import slugify
        from nautobot.dcim.models import Device, Interface, Location, Rack

        def slug(value):
            return slugify(str(value or ""))

        for obj in Location.objects.select_related("location_type", "parent"):
            self._add(
                DatumLocation(
                    location_type=slug(obj.location_type.name),
                    name=obj.name,
                    parent=obj.parent.name if obj.parent else "",
                )
            )
        for obj in Rack.objects.select_related("location", "status"):
            self._add(
                DatumRack(
                    name=obj.name,
                    location=obj.location.name,
                    status=slug(obj.status.name),
                    u_height=int(obj.u_height or 0),
                )
            )
        for obj in Device.objects.select_related(
            "location", "status", "role", "device_type__manufacturer", "platform", "rack"
        ):
            self._add(
                DatumDevice(
                    name=obj.name or "",
                    location=obj.location.name,
                    serial=obj.serial or "",
                    status=slug(obj.status.name),
                    role=slug(obj.role.name),
                    device_type=obj.device_type.model,
                    manufacturer=obj.device_type.manufacturer.name,
                    platform=obj.platform.name if obj.platform else "",
                    rack=obj.rack.name if obj.rack else "",
                    position="" if obj.position is None else str(obj.position),
                    face=str(obj.face or ""),
                )
            )
        for obj in Interface.objects.select_related("device__location"):
            self._add(
                DatumInterface(
                    device=obj.device.name or "",
                    device_location=obj.device.location.name,
                    name=obj.name,
                    type=str(obj.type or "").lower(),
                    enabled=bool(obj.enabled),
                    mac_address=str(obj.mac_address or ""),
                    description=obj.description or "",
                )
            )
        self._raise_if_duplicates()

    def _raise_if_duplicates(self):
        if self._duplicates:
            listing = "; ".join(
                f"{kind} {key!r} x{count + 1}"
                for (kind, key), count in sorted(self._duplicates.items())
            )
            raise DuplicateIdentityError(f"duplicate identity keys, nothing written: {listing}")


class BundleTarget(_ExportAdapter):
    """The previous bundle (empty if none yet); the sync brings it up to date."""

    def __init__(self, *args, path: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self.path = path

    def load(self):
        if not self.path or not os.path.exists(self.path):
            return
        for kind, rows in read_bundle(self.path)["records"].items():
            for row in rows:
                self.add(MODELS[kind](**row))

    def write(self, path: str) -> None:
        write_bundle(path, self.to_bundle())

    def to_bundle(self) -> dict:
        records = {
            kind: [{**obj.get_identifiers(), **obj.get_attrs()} for obj in self.get_all(kind)]
            for kind in KINDS
        }
        return build_bundle(records, source="nautobot", source_version=_nautobot_version())
