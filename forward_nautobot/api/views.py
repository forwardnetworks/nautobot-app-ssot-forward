"""REST API endpoints for Forward Field Integration.

Loaded only inside a running Nautobot (DRF present). Provides machine-readable
health / status / support-bundle endpoints for monitoring and automation — the
data the HTML diagnostic pages render, without scraping HTML, and never exposing a
stored credential.
"""

from __future__ import annotations

import json

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from forward_nautobot import ForwardNautobotConfig
from forward_nautobot.integrations.forward.ports.profile import ForwardPluginConfiguration
from forward_nautobot.integrations.forward.reporting import support_bundle_body
from forward_nautobot.views import (
    VIEW_PROFILE,
    _iter_persisted_profile_records,
    _select_profile_for_bundle,
)


class CanViewProfiles(IsAuthenticated):
    """Logged in, with view permission on connection profiles."""

    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.user.has_perm(VIEW_PROFILE)


def _summary(user=None) -> dict:
    profiles = _iter_persisted_profile_records(user)
    return ForwardPluginConfiguration(default_profile_name="", profiles=profiles).status_summary()


def _nautobot_version() -> str:
    try:
        from nautobot import __version__

        return str(__version__)
    except Exception:  # pragma: no cover - defensive
        return "unknown"


class ForwardHealthAPIView(APIView):
    """GET → a compact liveness/health verdict for monitoring probes."""

    permission_classes = [CanViewProfiles]

    def get(self, request, *args, **kwargs):
        summary = _summary(getattr(request, "user", None))
        profile_count = len(summary.get("profiles", []))
        needs_attention = int(summary.get("needs_attention_profiles", 0) or 0)
        last_failure = str(summary.get("last_failure") or "")
        if profile_count == 0:
            status = "unconfigured"
        elif last_failure or needs_attention:
            status = "degraded"
        else:
            status = "healthy"
        return Response(
            {
                "status": status,
                "healthy": status == "healthy",
                "plugin_version": ForwardNautobotConfig.version,
                "nautobot_version": _nautobot_version(),
                "profiles": profile_count,
                "ready_profiles": int(summary.get("ready_profiles", 0) or 0),
                "needs_attention_profiles": needs_attention,
                "last_run": summary.get("last_run") or "not recorded",
                "last_failure": last_failure or None,
            }
        )


class ForwardStatusAPIView(APIView):
    """GET → the full per-profile operational status summary as JSON."""

    permission_classes = [CanViewProfiles]

    def get(self, request, *args, **kwargs):
        return Response(_summary(getattr(request, "user", None)))


class ForwardSupportBundleAPIView(APIView):
    """GET → the last persisted (redacted) support bundle + its offline grade.

    ``?profile=<name>`` selects a profile; the default profile is used otherwise.
    ``?grade=false`` omits the grade.
    """

    permission_classes = [CanViewProfiles]

    def get(self, request, *args, **kwargs):
        requested = str(request.query_params.get("profile") or "").strip()
        profiles = _iter_persisted_profile_records(getattr(request, "user", None))
        profile = _select_profile_for_bundle(profiles, requested)
        payload = getattr(profile, "last_support_bundle_json", "") if profile is not None else ""
        if not payload:
            return Response({"detail": "No support bundle has been captured yet."}, status=404)
        bundle = json.loads(payload)
        include_grade = str(request.query_params.get("grade") or "true").lower() != "false"
        body = support_bundle_body(
            getattr(profile, "name", ""), bundle, include_grade=include_grade
        )
        return Response(body)
