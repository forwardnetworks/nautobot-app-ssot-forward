"""An externally shared bundle must not carry values just because they sit in a list."""

from forward_nautobot.integrations.forward.support import redact_support_bundle_payload


def test_external_bundle_redacts_list_values_under_unlisted_keys():
    payload = {
        "diagnostics": {"diff_detail": {"rows": [{"scope_devices": ["marker-host"]}]}},
        "unlisted": [["marker-nested"], ("marker-tuple",), {"create": 2}],
    }

    shared = redact_support_bundle_payload(payload, sharing_profile="external")

    assert "marker-" not in str(shared)
    assert shared["unlisted"][2] == {"create": 2}
