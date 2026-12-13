"""Feature flag for the datum export. Off unless explicitly enabled."""

from __future__ import annotations

SETTING = "datum_export_enabled"
DIR_SETTING = "datum_export_dir"


def _plugin_config() -> dict:
    try:
        from django.conf import settings

        return dict(getattr(settings, "PLUGINS_CONFIG", {}).get("forward_nautobot", {}) or {})
    except Exception:  # no Django, or settings not configured
        return {}


def datum_export_enabled() -> bool:
    return _plugin_config().get(SETTING) is True


def datum_export_dir() -> str:
    """Directory the sync job writes to. Jobs never take a path from the operator."""
    return str(_plugin_config().get(DIR_SETTING) or "")
