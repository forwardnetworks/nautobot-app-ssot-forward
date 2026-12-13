"""Offline export of Nautobot inventory for datum.

Off by default. Enable with ``PLUGINS_CONFIG["forward_nautobot"]["datum_export_enabled"] = True``.
Two entry points share one code path (``export.export_bundle``, wired by ``composition_root.export_datum_bundle``): the ``datum_export``
management command (manual) and the ``DatumExportDataTarget`` SSoT job (sync).
"""
