"""SSoT DataTarget job: Nautobot -> bundle. Only registered when the flag is on."""

from __future__ import annotations

from nautobot.apps.jobs import register_jobs
from nautobot_ssot.jobs.base import DataMapping, DataTarget

from ...composition_root import datum_export_dir, datum_source, datum_target
from .export import bundle_path


class DatumExportDataTarget(DataTarget):
    """Sync Nautobot inventory to the offline bundle in the configured directory."""

    class Meta:
        name = "Nautobot to datum (offline bundle)"
        description = (
            "Writes an offline inventory bundle for datum. Directory is set by the administrator."
        )
        has_sensitive_variables = False

    @classmethod
    def data_mappings(cls):
        return (
            DataMapping("Location", None, "location", None),
            DataMapping("Device", None, "device", None),
            DataMapping("Interface", None, "interface", None),
        )

    def _path(self) -> str:
        directory = datum_export_dir()
        if not directory:
            raise RuntimeError("datum_export_dir is not configured")
        return bundle_path(directory)

    def load_source_adapter(self):
        self.source_adapter = datum_source(job=self, sync=self.sync)
        self.source_adapter.load()

    def load_target_adapter(self):
        self.target_adapter = datum_target(self._path(), job=self, sync=self.sync)
        self.target_adapter.load()

    def sync_data(self, *args, **kwargs):
        super().sync_data(*args, **kwargs)
        if not self.dryrun:
            self.target_adapter.write(self._path())


jobs = [DatumExportDataTarget]
register_jobs(*jobs)
