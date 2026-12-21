"""The delete gate contrib_sync applies, driven through the injected domain policies.

Requirements (CLAUDE.md, delete gating): deletes are opt-in; with deletes on, a model whose
source slice came back empty, or that would lose more than the allowed fraction, is blocked
unless the operator overrides; an applied override is recorded with who, why and when.
"""

from __future__ import annotations

from types import SimpleNamespace

from forward_nautobot.integrations.forward.contrib_sync import _govern_deletes
from forward_nautobot.integrations.forward.delete_policy import DeleteControls
from forward_nautobot.integrations.forward.sync_policies import DomainSyncPolicies


class _Store:
    """A source or target store: model name -> unique ids."""

    def __init__(self, ids_by_model: dict[str, list[str]], top_level: list[str] | None = None):
        self._ids = ids_by_model
        if top_level is not None:
            self.top_level = top_level

    def get_all(self, model: str):
        return [SimpleNamespace(get_unique_id=lambda uid=uid: uid) for uid in self._ids[model]]


def _ids(prefix: str, count: int) -> list[str]:
    return [f"{prefix}-{index}" for index in range(count)]


def _stores():
    # "device": 10 in Nautobot, 9 still in Forward -> 1 delete (10%, under the 25% default).
    # "location": 4 in Nautobot, Forward returned none -> the zero-rows gate.
    source = _Store({"device": _ids("d", 9), "location": []})
    target = _Store(
        {"device": _ids("d", 10), "location": _ids("l", 4)}, top_level=["device", "location"]
    )
    return source, target


def test_deletes_off_allows_no_model_and_says_so():
    source, target = _stores()
    audit = _govern_deletes(
        source, target, allow_delete=False, controls=None, policies=DomainSyncPolicies()
    )
    assert target.delete_allowed_models == set()
    assert audit == {"allow_delete": False}


def test_deletes_on_allows_a_small_delete_and_blocks_an_empty_slice():
    source, target = _stores()
    audit = _govern_deletes(
        source,
        target,
        allow_delete=True,
        controls=DeleteControls(),
        policies=DomainSyncPolicies(),
    )
    assert target.delete_allowed_models == {"device"}
    assert audit["allow_delete"] is True
    assert audit["deletes_allowed_models"] == ["device"]
    assert [row["model"] for row in audit["deletes_blocked"]] == ["location"]
    assert audit["deletes_overridden"] == []
    assert "override" not in audit


def test_deletes_on_blocks_more_than_the_allowed_fraction():
    source = _Store({"device": _ids("d", 5)})
    target = _Store({"device": _ids("d", 10)}, top_level=["device"])
    audit = _govern_deletes(
        source,
        target,
        allow_delete=True,
        controls=DeleteControls(max_fraction=0.25),
        policies=DomainSyncPolicies(),
    )
    assert "device" not in target.delete_allowed_models
    assert [row["model"] for row in audit["deletes_blocked"]] == ["device"]


def test_an_override_allows_the_blocked_model_and_is_recorded():
    source, target = _stores()
    audit = _govern_deletes(
        source,
        target,
        allow_delete=True,
        controls=DeleteControls(override=True, user="operator", override_reason="site closed"),
        policies=DomainSyncPolicies(),
    )
    assert target.delete_allowed_models == {"device", "location"}
    assert [row["model"] for row in audit["deletes_overridden"]] == ["location"]
    assert audit["deletes_blocked"] == []
    assert audit["override"]["user"] == "operator"
    assert audit["override"]["reason"] == "site closed"
    assert audit["override"]["at"]
