"""Operator reporting: the metrics text and the support-bundle view the API and commands present."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .metrics import render_prometheus
from .support import grade_support_bundle


def metrics_text(
    records: Iterable[Any], *, now_epoch: float, ssot_sync_count: int | None = None
) -> str:
    """The Prometheus text exposition for these profile records at ``now_epoch``."""
    return render_prometheus(records, now_epoch=now_epoch, ssot_sync_count=ssot_sync_count)


def support_bundle_body(
    profile_name: str, bundle: dict[str, Any], *, include_grade: bool = True
) -> dict[str, Any]:
    """The API body for a captured support bundle, graded unless the caller opts out."""
    body: dict[str, Any] = {"profile": profile_name, "bundle": bundle}
    if include_grade:
        body["grade"] = grade_support_bundle(bundle)
    return body
