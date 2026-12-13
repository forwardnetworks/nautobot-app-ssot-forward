"""Real-database proof: the export reads real Nautobot rows and is incremental.

Run: nautobot-server shell < scripts/check_datum_export.py   (prints DATUM EXPORT: PASS)
"""

import os
import tempfile

from django.contrib.contenttypes.models import ContentType
from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer
from nautobot.extras.models import Role, Status

from forward_nautobot.composition_root import export_datum_bundle as export_bundle
from forward_nautobot.integrations.datum.bundle import read_bundle

ct_dev = ContentType.objects.get_for_model(Device)
ct_loc = ContentType.objects.get_for_model(Location)
status = Status.objects.get(name="Active")
status.content_types.add(ct_dev, ct_loc)
lt, _ = LocationType.objects.get_or_create(name="datum-proof-type")
lt.content_types.add(ct_dev)
loc, _ = Location.objects.get_or_create(
    name="datum-proof-loc", location_type=lt, defaults={"status": status}
)
mf, _ = Manufacturer.objects.get_or_create(name="datum-proof-mf")
dt, _ = DeviceType.objects.get_or_create(manufacturer=mf, model="datum-proof-dt")
role, _ = Role.objects.get_or_create(name="datum-proof-role")
role.content_types.add(ct_dev)
dev, _ = Device.objects.get_or_create(
    name="datum-proof-sw1",
    location=loc,
    defaults={"device_type": dt, "role": role, "status": status, "serial": "S1"},
)
try:
    path = os.path.join(tempfile.mkdtemp(), "b.json")
    first = export_bundle(path)
    names = [d["name"] for d in read_bundle(path)["records"]["device"]]
    assert "datum-proof-sw1" in names, names
    again = export_bundle(path)
    assert (again["create"], again["update"], again["delete"]) == (0, 0, 0), again
    dev.serial = "S2"
    dev.save()
    changed = export_bundle(path)
    assert changed["update"] == 1, changed
    export_bundle(path + ".dry", dry_run=True)
    assert not os.path.exists(path + ".dry")
    print("DATUM EXPORT: PASS", first["create"], changed["update"])
finally:
    dev.delete()
