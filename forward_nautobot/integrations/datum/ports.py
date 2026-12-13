"""Datum export ports: the inventory source and the bundle target the export use case drives."""

from __future__ import annotations

from typing import Any, Protocol


class ExportSource(Protocol):
    """The inventory to export (``adapters.NautobotExportSource`` reads Nautobot)."""

    def load(self) -> Any: ...

    def diff_to(self, target: Any) -> Any: ...

    def sync_to(self, target: Any) -> Any: ...


class ExportTarget(Protocol):
    """The previous bundle, brought up to date and written (``adapters.BundleTarget``)."""

    def load(self) -> Any: ...

    def write(self, path: str) -> None: ...
