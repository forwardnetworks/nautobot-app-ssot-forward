"""Sync port: the source and target stores the planners read, and the adapters that build them.

``adapters.ForwardSourceAdapter`` and ``adapters.NautobotTargetAdapter`` implement the stores;
``contrib_sync`` implements the writer. The domain names re-exported here are the ones those
adapters use to build and govern their records.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from ..delete_policy import (
    DeleteControls,
    allowed_models,
    build_delete_audit,
    evaluate_adapter_deletes,
)
from ..exceptions import ForwardClientError
from ..models import ForwardLoadedRecord, ForwardPlannedWrite, ForwardQuerySpec
from ..normalize import normalize_location_key
from ..queries import read_bundled_query_execution_source
from ..registry import (
    CORE_MODEL_MAPPINGS,
    CORE_MODEL_SLUGS,
    ForwardModelMapping,
    get_model_mapping,
    get_model_mappings,
)


class SourceStore(Protocol):
    """Raw Forward rows, by model slice."""

    model_mappings: tuple[ForwardModelMapping, ...]
    records: Mapping[str, Mapping[str, ForwardLoadedRecord]]

    def load_rows(self, model_slug: str, rows: Iterable[dict[str, Any]]) -> Any: ...

    def slice_for_model(self, model_slug: str) -> SourceStore: ...

    def count(self, model_slug: str) -> int: ...

    def as_support_summary(self) -> dict[str, Any]: ...


class TargetStore(Protocol):
    """The current Nautobot objects, by model slice."""

    model_mappings: tuple[ForwardModelMapping, ...]

    def load(self) -> Any: ...

    def get_all(self, model_name: str) -> Iterable[Any]: ...

    def slice_for_model(self, model_slug: str) -> TargetStore: ...

    def count(self, model_slug: str) -> int: ...

    def as_support_summary(self) -> dict[str, Any]: ...


class SyncAdapters(Protocol):
    """Builds the source and target stores for a set of model slices."""

    def source(self, *, model_names: tuple[str, ...], use_defaults: bool = True) -> SourceStore: ...

    def target(self, *, model_names: tuple[str, ...], use_defaults: bool = True) -> TargetStore: ...


class ContribWriter(Protocol):
    """Writes planned rows into Nautobot through nautobot-ssot contrib CRUD."""

    def run_contrib_full_sync(self, **kwargs: Any) -> dict[str, Any]: ...

    def run_contrib_cloud_sync(self, **kwargs: Any) -> dict[str, Any]: ...


class OverrideRecorder(Protocol):
    """Keeps a durable row for each delete override a write actually applied."""

    def __call__(self, profile: Any, plan: Any, write_execution: dict[str, Any]) -> None: ...


@dataclass(frozen=True, slots=True)
class IngestionOptions:
    """The run options an operator chose, already parsed."""

    publish_queries: bool = False
    overwrite_queries: bool = False
    delete_override_reason: str = ""
    acting_user: str = ""
    sharing_profile: str = "external"


@dataclass(frozen=True, slots=True)
class SyncDeps:
    """Everything with I/O that one ingestion run needs, supplied by a primary adapter."""

    forward_client: Callable[[Any], Any]
    ingestion_planner: Callable[[Any], Any]
    cloud_planner: Callable[[Any], Any]
    contrib: ContribWriter
    save_profile: Callable[[Any], Any]
    record_overrides: OverrideRecorder
    include_cloud: Callable[[], bool]
    include_cables: Callable[[], bool]


__all__ = [
    "CORE_MODEL_MAPPINGS",
    "CORE_MODEL_SLUGS",
    "ContribWriter",
    "DeleteControls",
    "ForwardClientError",
    "ForwardLoadedRecord",
    "ForwardModelMapping",
    "ForwardPlannedWrite",
    "ForwardQuerySpec",
    "IngestionOptions",
    "OverrideRecorder",
    "SourceStore",
    "SyncDeps",
    "SyncAdapters",
    "TargetStore",
    "allowed_models",
    "build_delete_audit",
    "evaluate_adapter_deletes",
    "get_model_mapping",
    "get_model_mappings",
    "normalize_location_key",
    "read_bundled_query_execution_source",
]
