"""Who may reach the plugin, and where a stored password may be sent.

Requirements:

* every UI and REST endpoint needs a login and the connection profile's Nautobot object
  permissions (view to read, add or change to save), restricted to the rows the user may see;
* a stored password is only ever sent to the stored base URL.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from forward_nautobot.integrations.forward.ports.profile import ForwardConnectionProfileRecord
from forward_nautobot.integrations.forward.sync import build_ingestion_request

try:
    from django.apps import apps as django_apps
    from django.db import connection

    _LIVE_DB = django_apps.ready and connection.vendor == "postgresql"
    _HAVE_DJANGO = django_apps.ready
except Exception:  # pragma: no cover - no Django in a bare environment
    _LIVE_DB = _HAVE_DJANGO = False

needs_django = pytest.mark.skipif(not _HAVE_DJANGO, reason="needs a Nautobot environment")

STORED = ForwardConnectionProfileRecord(
    name="primary",
    base_url="https://forward.example",
    username="svc",
    password="stored-secret",
    network_id="1",
    is_default=True,
)


def _run_with(**inputs):
    return build_ingestion_request(
        {"profile_name": "primary", **inputs}, dryrun=True, profiles=(STORED,)
    ).connection


# -- stored password ---------------------------------------------------------


@pytest.mark.parametrize(
    "inputs",
    [
        {"base_url": "https://elsewhere.example"},
        {"base_url": "http://forward.example"},
        {"base_url": "https://forward.example.elsewhere.example"},
        {"base_url": "https://elsewhere.example", "password": "   "},
        {"verify_tls": False},
    ],
)
def test_job_override_cannot_redirect_the_stored_password(inputs):
    with pytest.raises(Exception, match="password"):
        _run_with(**inputs)


def test_job_override_with_its_own_password_sends_only_that_password():
    connection = _run_with(base_url="https://elsewhere.example", password="mine")
    assert (connection.base_url, connection.password) == ("https://elsewhere.example", "mine")


@pytest.mark.parametrize(
    "base_url", ["", "   ", "\t\n", "https://forward.example", "https://forward.example/"]
)
def test_job_without_a_new_destination_uses_the_stored_password(base_url):
    connection = _run_with(base_url=base_url)
    assert connection.base_url.rstrip("/") == "https://forward.example"
    assert connection.password == "stored-secret"


def test_job_form_does_not_prefill_a_destination():
    """A prefilled URL would override every profile that points somewhere else."""
    from forward_nautobot.integrations.forward.jobs import ForwardInventoryDataSource

    var = ForwardInventoryDataSource.base_url
    attrs = getattr(var, "field_attrs", None) or getattr(var, "kwargs", {})
    assert not (attrs.get("initial") or attrs.get("default"))


def test_job_run_history_does_not_save_the_run_inputs(monkeypatch):
    # The package exports a ``jobs`` list, which would shadow the submodule.
    jobs = importlib.import_module("forward_nautobot.integrations.forward.jobs")

    row = SimpleNamespace(**STORED.as_dict())
    manager = SimpleNamespace(get=lambda name: row, update_or_create=None)
    monkeypatch.setattr(jobs, "ForwardConnectionProfile", SimpleNamespace(objects=manager))
    run = ForwardConnectionProfileRecord.from_mapping(
        {"base_url": "https://elsewhere.example", "password": "mine", "verify_tls": False},
        existing=STORED,
    ).with_run_history(last_run_at="now", last_failure="boom")

    jobs._save_profile_record(run)

    assert (row.base_url, row.password, row.verify_tls) == (
        "https://forward.example",
        "stored-secret",
        True,
    )
    assert (row.last_run_at, row.last_failure) == ("now", "boom")


@pytest.mark.parametrize(
    "inputs, moves",
    [
        ({}, True),
        ({"network_id": "2"}, False),
        ({"base_url": "https://elsewhere.example", "password": "mine"}, False),
    ],
)
def test_only_a_run_against_the_profile_moves_its_diff_baseline(monkeypatch, inputs, moves):
    jobs = importlib.import_module("forward_nautobot.integrations.forward.jobs")

    row = SimpleNamespace(**STORED.as_dict())
    manager = SimpleNamespace(get=lambda name: row)
    monkeypatch.setattr(jobs, "ForwardConnectionProfile", SimpleNamespace(objects=manager))
    run = ForwardConnectionProfileRecord.from_mapping(inputs, existing=STORED).with_run_history(
        last_run_at="now", last_snapshot_id="snap-9", last_scope_fingerprint="f9"
    )

    jobs._save_profile_record(run)

    assert row.last_run_at == "now"
    assert (row.last_snapshot_id, row.last_scope_fingerprint) == (
        ("snap-9", "f9") if moves else ("", "")
    )


def test_a_run_without_a_saved_profile_creates_none(monkeypatch):
    jobs = importlib.import_module("forward_nautobot.integrations.forward.jobs")
    written = []

    def missing(name):
        raise LookupError(name)

    manager = SimpleNamespace(
        get=missing,
        create=lambda **kwargs: written.append(kwargs),
        update_or_create=lambda **kwargs: written.append(kwargs),
    )
    monkeypatch.setattr(jobs, "ForwardConnectionProfile", SimpleNamespace(objects=manager))

    jobs._save_profile_record(ForwardConnectionProfileRecord(name="aaa", password="mine"))

    assert written == []


# -- access to the endpoints -------------------------------------------------

UI_PATHS = (
    "",
    "diagnostics/",
    "status/",
    "configuration/",
    "slices/devices/",
    "support-bundle/",
)


def _view_for(path):
    from django.urls import resolve

    from forward_nautobot import urls  # noqa: F401 - registered by the plugin loader

    return resolve(f"/plugins/forward/{path}")


class _User:
    def __init__(self, *, authenticated, perms=()):
        self.is_authenticated = authenticated
        self._perms = set(perms)

    def has_perm(self, perm, obj=None):
        return perm in self._perms

    def has_perms(self, perms, obj=None):
        return all(self.has_perm(perm) for perm in perms)


def _call(path, user, method="get"):
    from django.test import RequestFactory

    match = _view_for(path)
    request = getattr(RequestFactory(), method)(f"/plugins/forward/{path}")
    request.user = user
    return match.func(request, *match.args, **match.kwargs)


@needs_django
@pytest.mark.parametrize("path", UI_PATHS)
def test_anonymous_is_sent_to_login(path):
    # Even where a deployment exempts view permissions, anonymous users hold none here.
    everything = ("forward_nautobot.view_forwardconnectionprofile",)
    response = _call(path, _User(authenticated=False, perms=everything))
    assert response.status_code == 302
    assert "login" in response["Location"]


@needs_django
@pytest.mark.parametrize("path", UI_PATHS)
def test_user_without_permission_is_refused(path):
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        _call(path, _User(authenticated=True))


@needs_django
def test_view_permission_alone_cannot_save():
    from django.core.exceptions import PermissionDenied

    viewer = _User(authenticated=True, perms=("forward_nautobot.view_forwardconnectionprofile",))
    with pytest.raises(PermissionDenied):
        _call("configuration/", viewer, method="post")


# -- the real stack: object permissions, CSRF, the form ----------------------

if _LIVE_DB:
    from django.contrib.auth import get_user_model
    from django.contrib.contenttypes.models import ContentType
    from django.test import Client, TestCase

    from forward_nautobot.models import ForwardConnectionProfile

    CONFIG = "/plugins/forward/configuration/"

    class RealStackAccessTests(TestCase):
        def setUp(self):
            for name in ("primary", "other"):
                ForwardConnectionProfile.objects.create(
                    name=name,
                    base_url=f"https://{name}.example.com",
                    username="svc",
                    password=f"{name}-secret",
                    last_support_bundle_json=f'{{"bundle":"{name}"}}',
                    is_default=name == "primary",
                )

        def _client(self, *actions, only=None, username="someone"):
            from nautobot.users.models import ObjectPermission

            user = get_user_model().objects.create_user(username=username)
            if actions:
                permission = ObjectPermission.objects.create(
                    name=username,
                    actions=list(actions),
                    constraints={"name": only} if only else None,
                )
                permission.object_types.add(
                    ContentType.objects.get_for_model(ForwardConnectionProfile)
                )
                permission.users.add(user)
            client = Client(enforce_csrf_checks=True)
            client.force_login(user)
            return client

        def _submit(self, client, **fields):
            """Post the form as a browser does: with the token the page itself carries."""
            import re

            page = client.get(CONFIG)
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode())
            if token:
                value = token.group(1)
            else:  # add/change without view: the page is refused, any token cookie will do
                client.get("/login/", follow=True)
                value = client.cookies["csrftoken"].value
            data = {"verify_tls": "1", "csrfmiddlewaretoken": value, **fields}
            return client.post(CONFIG, data)

        def _row(self, name):
            return ForwardConnectionProfile.objects.get(name=name).to_record()

        def test_the_page_carries_its_own_csrf_token(self):
            page = self._client("view").get(CONFIG)
            self.assertIn('name="csrfmiddlewaretoken"', page.content.decode())

        def test_the_returned_page_can_be_resubmitted(self):
            from html.parser import HTMLParser

            class Form(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.fields, self.select = {}, None

                def handle_endtag(self, tag):
                    if tag == "form":
                        self.inside = False

                def handle_starttag(self, tag, attrs):
                    attrs = dict(attrs)
                    # Only the profile form: a browser submits no other form's controls,
                    # and Nautobot's layout has inputs of its own.
                    if tag == "form":
                        self.inside = attrs.get("id") == "forward-profile-form"
                    if not getattr(self, "inside", False):
                        return
                    if tag == "input" and (attrs.get("type") != "checkbox" or "checked" in attrs):
                        self.fields[attrs["name"]] = attrs.get("value", "")
                    elif tag == "select":
                        self.select = attrs["name"]
                    elif tag == "option" and "selected" in attrs:
                        self.fields[self.select] = attrs["value"]

            client = self._client("view", "change")
            refused = self._submit(
                client,
                name="primary",
                base_url="https://elsewhere.example.com",
                delete_policy="mark_inactive",
                sync_mode="all",
            )
            form = Form()
            form.feed(refused.content.decode())
            client.post(CONFIG, {**form.fields, "password": "new"})
            row = self._row("primary")
            self.assertEqual(
                (row.base_url, row.password, row.delete_policy, row.sync_mode),
                ("https://elsewhere.example.com", "new", "mark_inactive", "all"),
            )
            self.assertEqual(ForwardConnectionProfile.objects.count(), 2)

        def test_a_row_that_may_not_change_does_not_confirm_its_url(self):
            client = self._client("view", "change", only="other")
            for guess in ("https://primary.example.com", "https://guess.example.com"):
                response = self._submit(client, name="primary", base_url=guess)
                self.assertEqual(response.status_code, 403, guess)

        def test_save_stores_what_was_typed(self):
            client = self._client("view", "add", "change")
            response = self._submit(client, name="third", base_url="https://third.example.com")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self._row("third").base_url, "https://third.example.com")
            self.assertEqual(ForwardConnectionProfile.objects.count(), 3)

        def test_new_base_url_needs_the_password_again(self):
            client = self._client("view", "change")
            response = self._submit(
                client, name="primary", base_url="https://elsewhere.example.com"
            )
            self.assertIn("password", response.content.decode().lower())
            self.assertEqual(self._row("primary").base_url, "https://primary.example.com")
            self._submit(
                client, name="primary", base_url="https://elsewhere.example.com", password="new"
            )
            row = self._row("primary")
            self.assertEqual((row.base_url, row.password), ("https://elsewhere.example.com", "new"))

        def test_unchanged_base_url_keeps_the_password(self):
            client = self._client("view", "change")
            self._submit(
                client, name="primary", base_url="https://primary.example.com", network_id="7"
            )
            row = self._row("primary")
            self.assertEqual((row.network_id, row.password), ("7", "primary-secret"))

        def test_reads_are_restricted_to_permitted_rows(self):
            client = self._client("view", only="other")
            for path in ("", "status/", "configuration/", "diagnostics/"):
                body = client.get(f"/plugins/forward/{path}").content.decode()
                self.assertNotIn("primary.example.com", body, path)
                self.assertNotIn("primary-secret", body, path)
            for prefix in ("/plugins/forward", "/api/plugins/forward"):
                hidden = client.get(f"{prefix}/support-bundle/?profile=primary")
                self.assertEqual(hidden.status_code, 404, prefix)
                seen = client.get(f"{prefix}/support-bundle/?profile=other")
                self.assertEqual(seen.status_code, 200, prefix)
            status = client.get("/api/plugins/forward/status/").json()
            self.assertEqual([p["name"] for p in status["profiles"]], ["other"])
            health = client.get("/api/plugins/forward/health/").json()
            self.assertEqual(health["profiles"], 1)

        def test_rest_api_refuses_users_without_permission(self):
            client = self._client()
            for name in ("health", "status", "support-bundle"):
                url = f"/api/plugins/forward/{name}/"
                self.assertEqual(client.get(url).status_code, 403, url)
                self.assertIn(Client().get(url).status_code, (401, 403), url)

        def test_change_is_limited_to_permitted_rows(self):
            client = self._client("view", "change", only="other")
            response = self._submit(
                client, name="primary", base_url="https://primary.example.com", network_id="9"
            )
            self.assertEqual(response.status_code, 403)
            self.assertEqual(self._row("primary").network_id, "")

        def test_change_alone_cannot_create(self):
            client = self._client("view", "change")
            response = self._submit(client, name="third", base_url="https://third.example.com")
            self.assertEqual(response.status_code, 403)
            self.assertFalse(ForwardConnectionProfile.objects.filter(name="third").exists())

        def test_add_alone_cannot_overwrite(self):
            client = self._client("view", "add")
            response = self._submit(
                client, name="primary", base_url="https://primary.example.com", network_id="9"
            )
            self.assertEqual(response.status_code, 403)
            self.assertEqual(self._row("primary").network_id, "")

        def test_add_constraint_applies_to_the_new_row(self):
            client = self._client("view", "add", only="allowed")
            response = self._submit(client, name="third", base_url="https://third.example.com")
            self.assertEqual(response.status_code, 403)
            self.assertFalse(ForwardConnectionProfile.objects.filter(name="third").exists())

        def test_cannot_take_the_default_from_a_row_it_may_not_change(self):
            client = self._client("view", "change", only="other")
            response = self._submit(
                client, name="other", base_url="https://other.example.com", is_default="1"
            )
            self.assertEqual(response.status_code, 403)
            self.assertTrue(self._row("primary").is_default)
            self.assertFalse(self._row("other").is_default)
