"""Profile port: the record and policy types the ORM adapter persists, and the store it implements."""

from __future__ import annotations

from typing import Protocol

from ..models import LATEST_PROCESSED_SNAPSHOT, ForwardConnectionSettings
from ..profile import (
    DELETE_POLICIES,
    SYNC_MODES,
    WRITE_DEFAULT_FIELD_NAMES,
    ForwardConnectionProfileRecord,
    ForwardPluginConfiguration,
    ForwardProfileStatus,
    build_sync_scope_fingerprint,
    coerce_sync_mode,
)


class ProfileStore(Protocol):
    """Persists a connection profile record (the ORM adapter implements it)."""

    def __call__(
        self, record: ForwardConnectionProfileRecord
    ) -> ForwardConnectionProfileRecord: ...


__all__ = [
    "DELETE_POLICIES",
    "LATEST_PROCESSED_SNAPSHOT",
    "SYNC_MODES",
    "WRITE_DEFAULT_FIELD_NAMES",
    "ForwardConnectionProfileRecord",
    "ForwardConnectionSettings",
    "ForwardPluginConfiguration",
    "ForwardProfileStatus",
    "ProfileStore",
    "build_sync_scope_fingerprint",
    "coerce_sync_mode",
]
