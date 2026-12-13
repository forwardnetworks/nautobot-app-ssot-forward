"""The offline bundle: a versioned JSON file an external package can read.

Stdlib only, so the external package can vendor this module unchanged. The bundle
is the contract between the two sides; bump SCHEMA_VERSION on any incompatible change.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime

SCHEMA = "inventory-export"
SCHEMA_VERSION = 1
KINDS = ("location", "device", "interface", "rack")
SOURCES = ("netbox", "nautobot")


class BundleError(ValueError):
    pass


def _canonical(records: dict) -> bytes:
    return json.dumps(records, sort_keys=True, separators=(",", ":")).encode()


def build_bundle(records: dict[str, list[dict]], source: str, source_version: str = "") -> dict:
    if source not in SOURCES:
        raise BundleError(f"source must be one of {SOURCES}")
    unknown = set(records) - set(KINDS)
    if unknown:
        raise BundleError(f"unknown record kinds: {sorted(unknown)}")
    full = {kind: sorted(records.get(kind, []), key=_sort_key) for kind in KINDS}
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "source": source,
        "source_version": str(source_version),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "counts": {kind: len(rows) for kind, rows in full.items()},
        "sha256": hashlib.sha256(_canonical(full)).hexdigest(),
        "records": full,
    }


def _sort_key(row: dict) -> str:
    return json.dumps(row, sort_keys=True)


def validate_bundle(bundle: dict) -> None:
    if bundle.get("schema") != SCHEMA:
        raise BundleError("not an inventory export bundle")
    if bundle.get("schema_version") != SCHEMA_VERSION:
        raise BundleError(f"unsupported schema_version {bundle.get('schema_version')!r}")
    records = bundle.get("records")
    # Readers ignore kinds they do not know: adding a kind is not a schema bump.
    if not isinstance(records, dict) or not set(KINDS) <= set(records):
        raise BundleError("records must contain at least: " + ", ".join(KINDS))
    if bundle.get("source") not in SOURCES:
        raise BundleError("missing or unknown source")
    if hashlib.sha256(_canonical(records)).hexdigest() != bundle.get("sha256"):
        raise BundleError("sha256 does not match records (file edited or truncated)")
    for kind, rows in records.items():
        if bundle.get("counts", {}).get(kind) != len(rows):
            raise BundleError(f"count mismatch for {kind}")


def write_bundle(path: str, bundle: dict) -> None:
    """Atomic: a reader never sees a half-written file."""
    validate_bundle(bundle)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".export-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(bundle, handle, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_bundle(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        bundle = json.load(handle)
    validate_bundle(bundle)
    return bundle
