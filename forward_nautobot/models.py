"""Persistent plugin configuration helpers for Forward Nautobot."""

from __future__ import annotations

import base64
import hashlib
from dataclasses import replace

# Re-exported so ``forward_nautobot.models.<name>`` keeps working after the pure profile
# code moved to the domain module ``integrations/forward/profile.py``.
from .integrations.forward.ports.profile import DELETE_POLICIES as DELETE_POLICIES
from .integrations.forward.ports.profile import (
    LATEST_PROCESSED_SNAPSHOT,
    ForwardConnectionSettings,
)
from .integrations.forward.ports.profile import SYNC_MODES as SYNC_MODES
from .integrations.forward.ports.profile import (
    WRITE_DEFAULT_FIELD_NAMES as WRITE_DEFAULT_FIELD_NAMES,
)
from .integrations.forward.ports.profile import (
    ForwardConnectionProfileRecord as ForwardConnectionProfileRecord,
)
from .integrations.forward.ports.profile import (
    ForwardPluginConfiguration as ForwardPluginConfiguration,
)
from .integrations.forward.ports.profile import ForwardProfileStatus as ForwardProfileStatus

PASSWORD_ENCRYPTION_PREFIX = "fernet:"


def _django_secret_key() -> str:
    try:
        from django.conf import settings

        return str(getattr(settings, "SECRET_KEY", "") or "")
    except Exception:  # pragma: no cover - only reached without configured Django
        return ""


def _fernet_for_secret(secret_key: str | None = None):
    secret = str(secret_key if secret_key is not None else _django_secret_key())
    if not secret:
        return None
    from cryptography.fernet import Fernet

    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt_password(value: str, *, secret_key: str | None = None) -> str:
    password = str(value or "")
    if not password or password.startswith(PASSWORD_ENCRYPTION_PREFIX):
        return password
    fernet = _fernet_for_secret(secret_key)
    if fernet is None:
        return password
    token = fernet.encrypt(password.encode("utf-8")).decode("utf-8")
    return f"{PASSWORD_ENCRYPTION_PREFIX}{token}"


def _decrypt_password(value: str, *, secret_key: str | None = None) -> str:
    password = str(value or "")
    if not password.startswith(PASSWORD_ENCRYPTION_PREFIX):
        return password
    fernet = _fernet_for_secret(secret_key)
    if fernet is None:
        return ""
    token = password.removeprefix(PASSWORD_ENCRYPTION_PREFIX).encode("utf-8")
    try:
        return fernet.decrypt(token).decode("utf-8")
    except Exception:
        return ""


try:
    from django.db import models
    from nautobot.apps.models import BaseModel
except Exception:  # pragma: no cover - local compatibility import path
    models = None

    class BaseModel:  # type: ignore[too-many-ancestors]
        """Fallback base class when Nautobot is not installed locally."""


if models is not None:

    class ForwardConnectionProfile(BaseModel):  # type: ignore[too-many-ancestors]
        """Database-backed plugin configuration record for Forward connections."""

        name = models.CharField(max_length=128, unique=True)
        base_url = models.URLField(default="https://fwd.app")
        username = models.CharField(max_length=255, blank=True, default="")
        password = models.CharField(max_length=255, blank=True, default="")
        network_id = models.CharField(max_length=64, blank=True, default="")
        verify_tls = models.BooleanField(default=True)
        snapshot_id = models.CharField(
            max_length=128,
            blank=True,
            default=LATEST_PROCESSED_SNAPSHOT,
        )
        enabled_models = models.JSONField(default=list, blank=True)
        sync_mode = models.CharField(max_length=16, default="network")
        device_vendors = models.JSONField(default=list, blank=True)
        device_types = models.JSONField(default=list, blank=True)
        device_models = models.JSONField(default=list, blank=True)
        cloud_types = models.JSONField(default=list, blank=True)
        cloud_account_ids = models.JSONField(default=list, blank=True)
        query_contract_version = models.CharField(max_length=32, default="v2")
        default_location_type_name = models.CharField(max_length=128, blank=True, default="")
        default_location_status_name = models.CharField(max_length=128, blank=True, default="")
        default_device_role_name = models.CharField(max_length=128, blank=True, default="")
        default_device_status_name = models.CharField(max_length=128, blank=True, default="")
        delete_policy = models.CharField(max_length=32, default="ignore")
        is_default = models.BooleanField(default=False)
        last_run_at = models.CharField(max_length=128, blank=True, default="")
        last_failure = models.TextField(blank=True, default="")
        last_support_bundle = models.CharField(max_length=255, blank=True, default="")
        last_support_bundle_json = models.TextField(blank=True, default="")
        last_query_reference = models.CharField(max_length=255, blank=True, default="")
        last_query_mode = models.CharField(max_length=64, blank=True, default="")
        last_snapshot_id = models.CharField(max_length=128, blank=True, default="")
        last_scope_fingerprint = models.CharField(max_length=64, blank=True, default="")

        class Meta:
            ordering = ["name"]

        def to_record(self) -> ForwardConnectionProfileRecord:
            return ForwardConnectionProfileRecord(
                name=self.name,
                base_url=self.base_url,
                username=self.username,
                password=_decrypt_password(self.password),
                network_id=self.network_id,
                verify_tls=self.verify_tls,
                snapshot_id=self.snapshot_id,
                enabled_models=tuple(
                    str(name).strip() for name in self.enabled_models if str(name).strip()
                ),
                sync_mode=self.sync_mode,
                device_vendors=tuple(
                    str(name).strip() for name in self.device_vendors if str(name).strip()
                ),
                device_types=tuple(
                    str(name).strip() for name in self.device_types if str(name).strip()
                ),
                device_models=tuple(
                    str(name).strip() for name in self.device_models if str(name).strip()
                ),
                cloud_types=tuple(
                    str(name).strip() for name in self.cloud_types if str(name).strip()
                ),
                cloud_account_ids=tuple(
                    str(name).strip() for name in self.cloud_account_ids if str(name).strip()
                ),
                query_contract_version=self.query_contract_version,
                default_location_type_name=self.default_location_type_name,
                default_location_status_name=self.default_location_status_name,
                default_device_role_name=self.default_device_role_name,
                default_device_status_name=self.default_device_status_name,
                delete_policy=self.effective_delete_policy,
                is_default=self.is_default,
                last_run_at=self.last_run_at,
                last_failure=self.last_failure,
                last_support_bundle=self.last_support_bundle,
                last_support_bundle_json=self.last_support_bundle_json,
                last_query_reference=self.last_query_reference,
                last_query_mode=self.last_query_mode,
                last_snapshot_id=self.last_snapshot_id,
                last_scope_fingerprint=self.last_scope_fingerprint,
            )

        def to_connection_settings(self) -> ForwardConnectionSettings:
            return self.to_record().to_connection_settings()

        def save(self, *args, **kwargs):
            self.password = _encrypt_password(self.password)
            return super().save(*args, **kwargs)

        @property
        def effective_delete_policy(self) -> str:
            candidate = str(self.delete_policy or "").strip()
            return candidate if candidate in DELETE_POLICIES else "ignore"

    class ForwardDeleteOverride(BaseModel):  # type: ignore[too-many-ancestors]
        """One applied delete override: who forced deletes past the governor, and why.

        The support bundle carries this for the latest run only, and the next run
        replaces it. Overrides are the one place an operator deliberately bypasses
        a safety control, so each is kept as its own row. ``profile_name`` is stored
        alongside the link so the record survives deleting the profile.
        """

        # A lazy reference: it resolves in the real app, and it keeps this module
        # importable with a stand-in base model (the job-refresh regression test).
        profile = models.ForeignKey(
            "forward_nautobot.ForwardConnectionProfile",
            null=True,
            blank=True,
            on_delete=models.SET_NULL,
            related_name="delete_overrides",
        )
        profile_name = models.CharField(max_length=128, blank=True, default="")
        user = models.CharField(max_length=255, blank=True, default="")
        reason = models.TextField(blank=True, default="")
        snapshot_id = models.CharField(max_length=128, blank=True, default="")
        overridden = models.JSONField(default=list, blank=True)
        created_at = models.DateTimeField(auto_now_add=True)

        class Meta:
            ordering = ["-created_at"]

        def __str__(self) -> str:
            return f"{self.profile_name or 'profile'} override by {self.user or 'unknown'}"

else:
    ForwardConnectionProfile = ForwardConnectionProfileRecord
    ForwardDeleteOverride = None  # type: ignore[assignment,misc]


def profile_records(manager) -> tuple[ForwardConnectionProfileRecord, ...]:
    """Every persisted connection profile, as records (empty when there is no manager)."""
    if manager is None or not hasattr(manager, "all"):
        return ()
    try:
        records = list(manager.all())
    except Exception:  # pragma: no cover - defensive
        return ()
    return tuple(
        record.to_record() if hasattr(record, "to_record") else record for record in records
    )


def save_profile_record(
    record: ForwardConnectionProfileRecord,
    *,
    manager,
) -> ForwardConnectionProfileRecord | None:
    """Create or update the persisted profile for ``record`` (keeps a stored password)."""
    if manager is None:
        return None
    existing = None
    if hasattr(manager, "get"):
        try:
            existing = manager.get(name=record.name)
        except Exception:  # pragma: no cover - defensive
            existing = None
    if (
        existing is not None
        and not record.password
        and record.sends_to(getattr(existing, "base_url", record.base_url))
    ):
        record = replace(record, password=str(getattr(existing, "password", "") or ""))
    data = record.as_dict()
    data["enabled_models"] = list(record.enabled_models)
    defaults = {key: value for key, value in data.items() if key != "name"}
    if hasattr(manager, "update_or_create"):
        obj, _created = manager.update_or_create(name=record.name, defaults=defaults)
    elif existing is not None:
        obj = existing
        for key, value in defaults.items():
            setattr(obj, key, value)
        if hasattr(obj, "save"):
            obj.save()
    elif hasattr(manager, "create"):
        obj = manager.create(name=record.name, **defaults)
    else:  # pragma: no cover - defensive
        return None

    if record.is_default and hasattr(manager, "all"):
        try:
            for other in manager.all():
                if getattr(other, "name", None) == record.name:
                    continue
                if getattr(other, "is_default", False):
                    other.is_default = False
                    if hasattr(other, "save"):
                        other.save(update_fields=["is_default"])
        except Exception:  # pragma: no cover - defensive
            pass

    return obj.to_record() if hasattr(obj, "to_record") else record


RUN_HISTORY_FIELDS: tuple[str, ...] = (
    "last_run_at",
    "last_failure",
    "last_support_bundle",
    "last_support_bundle_json",
    "last_query_reference",
    "last_query_mode",
    "last_snapshot_id",
    "last_scope_fingerprint",
)
BASELINE_FIELDS: tuple[str, ...] = ("last_snapshot_id", "last_scope_fingerprint")


def save_run_history(
    record: ForwardConnectionProfileRecord,
    *,
    manager,
) -> ForwardConnectionProfileRecord | None:
    """Record a run on its saved profile, writing none of the run's inputs into it.

    A job's inputs override the profile for that run only. Permission to run a job is
    not permission to add a profile or to change where one connects, so a run with no
    saved profile records nothing.
    """
    if manager is None:
        return None
    try:
        row = manager.get(name=record.name)
    except Exception:  # no saved profile of this name
        return None
    fields = list(RUN_HISTORY_FIELDS)
    # The diff baseline belongs to one server and network: a run elsewhere must not move it.
    if not record.sends_to(row.base_url) or record.network_id != row.network_id:
        fields = [name for name in fields if name not in BASELINE_FIELDS]
    for field_name in fields:
        setattr(row, field_name, getattr(record, field_name))
    if hasattr(row, "save"):
        row.save(update_fields=fields)
    return row.to_record() if hasattr(row, "to_record") else record


def save_profile_record_for_user(
    record: ForwardConnectionProfileRecord,
    *,
    manager,
    user,
) -> ForwardConnectionProfileRecord | None:
    """``save_profile_record`` under the user's Nautobot object permissions.

    Raises ``PermissionError`` when the user may not add or change the row (or
    another default profile that saving this one would un-default).
    """
    if not hasattr(manager, "restrict"):
        return save_profile_record(record, manager=manager)
    if user is None:
        raise PermissionError("No user to authorize the profile save.")
    from django.db import transaction

    with transaction.atomic():
        exists = manager.filter(name=record.name).exists()
        changeable = manager.restrict(user, "change")
        if exists and not changeable.filter(name=record.name).exists():
            raise PermissionError(f"Not permitted to change profile {record.name}.")
        if record.is_default:
            others = manager.filter(is_default=True).exclude(name=record.name)
            if others.exclude(pk__in=changeable.values("pk")).exists():
                raise PermissionError("Not permitted to change the current default profile.")
        saved = save_profile_record(record, manager=manager)
        # Object-permission constraints apply to the row as saved, so check it afterwards;
        # raising here rolls the write back.
        action = "change" if exists else "add"
        if not manager.restrict(user, action).filter(name=record.name).exists():
            raise PermissionError(f"Not permitted to {action} profile {record.name}.")
    return saved
