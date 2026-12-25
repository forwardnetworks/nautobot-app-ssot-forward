"""Every plugin URL name the pages link to resolves to a view."""

import pytest

from forward_nautobot.urls import urlpatterns

EXPECTED = {
    "home",
    "diagnostics",
    "status",
    "configuration",
    "slice-detail",
    "support-bundle-download",
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_smoke_url_names_are_kept(name):
    assert name in {pattern.name for pattern in urlpatterns}
