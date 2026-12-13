"""Forward API port: what the use cases ask of Forward. ``client.ForwardClient`` implements it."""

from __future__ import annotations

from typing import Any, Protocol

from ..exceptions import ForwardClientError, ForwardConfigurationError
from ..models import LATEST_PROCESSED_SNAPSHOT, ForwardConnectionSettings, ForwardQuerySpec
from ..registry import DEFAULT_QUERY_DIRECTORY


class ForwardApi(Protocol):
    """The Forward operations the plugin's use cases call."""

    @property
    def counters(self) -> Any: ...

    def nqe_execution_telemetry(self) -> Any: ...

    def get_networks(self) -> list[dict[str, Any]]: ...

    def get_snapshots(
        self, network_id: str, *, include_archived: bool = False, limit: int = 100
    ) -> list[dict[str, Any]]: ...

    def get_snapshot_metrics(self, snapshot_id: str) -> dict[str, Any]: ...

    def resolve_snapshot_id(self, network_id: str, snapshot_id: str | None) -> str: ...

    def resolve_query_spec(self, query_spec: ForwardQuerySpec) -> ForwardQuerySpec: ...

    def run_nqe_query(
        self,
        *,
        query_spec: ForwardQuerySpec,
        network_id: str | None = None,
        snapshot_id: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        fetch_all: bool = False,
    ) -> list[dict[str, Any]]: ...

    def run_nqe_diff(
        self,
        *,
        query_id: str,
        before_snapshot_id: str,
        after_snapshot_id: str,
        commit_id: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        fetch_all: bool = False,
    ) -> list[dict[str, Any]]: ...

    def get_nqe_repository_query_index(
        self, *, repository: str = "org", commit_id: str = "head"
    ) -> dict[str, Any]: ...

    def get_committed_nqe_query(
        self,
        *,
        repository: str = "org",
        query_path: str,
        commit_id: str = "head",
        require_source_code: bool = False,
    ) -> dict[str, Any]: ...

    def get_nqe_query_history(self, query_id: str) -> list[dict[str, Any]]: ...

    def get_org_nqe_draft_changes(self) -> list[dict[str, Any]]: ...

    def add_org_nqe_directory(self, *, directory_path: str) -> None: ...

    def add_org_nqe_query(self, *, query_path: str, source_code: str) -> None: ...

    def edit_org_nqe_query(
        self, *, query_path: str, source_code: str, query_id: str, commit_id: str
    ) -> None: ...

    def discard_org_nqe_draft_change(self, *, path: str) -> None: ...

    def dry_run_org_nqe_queries(
        self, *, query_paths: list[str], snapshot_id: str | None = None
    ) -> dict[str, Any]: ...

    def commit_org_nqe_queries(self, *, query_paths: list[str], message: str) -> str: ...


__all__ = [
    "DEFAULT_QUERY_DIRECTORY",
    "LATEST_PROCESSED_SNAPSHOT",
    "ForwardApi",
    "ForwardClientError",
    "ForwardConfigurationError",
    "ForwardConnectionSettings",
    "ForwardQuerySpec",
]
