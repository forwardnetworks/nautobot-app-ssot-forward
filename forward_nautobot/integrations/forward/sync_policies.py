"""The domain behaviour the sync adapters apply, handed to them by the composition root.

An adapter may not import the domain (ADR-2611230745 decision 4). The source and target
adapters and the contrib writer receive this object instead, typed by the ``SyncPolicies``
port: which model slices a run covers, how location names are keyed, the inline source of a
bundled query, and the per-model delete decision with its audit record.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .delete_policy import (
    DeleteControls,
    allowed_models,
    build_delete_audit,
    evaluate_adapter_deletes,
)
from .normalize import LocationCanonicalizer
from .queries import read_bundled_query_execution_source
from .registry import ForwardModelMapping, get_model_mapping, get_model_mappings


class DomainSyncPolicies:
    """``SyncPolicies`` over the registry, the location normalizer, the bundled queries and
    the delete policy."""

    def model_mappings(
        self, model_names: tuple[str, ...] | list[str] | None = None
    ) -> tuple[ForwardModelMapping, ...]:
        return tuple(get_model_mappings(model_names))

    def model_mapping(self, slug: str) -> ForwardModelMapping:
        return get_model_mapping(slug)

    def location_canonicalizer(self) -> LocationCanonicalizer:
        return LocationCanonicalizer()

    def query_execution_source(self, query_file: str) -> str:
        return read_bundled_query_execution_source(query_file)

    def govern_deletes(
        self,
        source: Any,
        target: Any,
        model_names: Iterable[str],
        *,
        controls: DeleteControls,
        at: str,
    ) -> tuple[set[str], dict[str, Any]]:
        """The models whose deletes may run, and the audit record of the decision."""
        decisions = evaluate_adapter_deletes(
            source,
            target,
            list(model_names),
            max_fraction=controls.max_fraction,
            override=controls.override,
        )
        audit = build_delete_audit(
            decisions,
            allow_delete=True,
            user=controls.user,
            override_reason=controls.override_reason,
            at=at,
        )
        return allowed_models(decisions), audit
