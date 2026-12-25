"""The plugin's pages and object panel as a browser gets them (needs a real Nautobot).

Requirements:

* the pages use Nautobot's layout and theme, with no styles of their own;
* every form control has a label; raw JSON sits behind a closed ``<details>``; scrollable
  areas are keyboard reachable;
* Device and Location pages say when an object is managed by the Forward sync, and show
  profile facts only to users allowed to view those profiles.
"""

from __future__ import annotations

from html.parser import HTMLParser

import pytest

try:
    from django.apps import apps as django_apps
    from django.db import connection

    _LIVE_DB = django_apps.ready and connection.vendor == "postgresql"
except Exception:  # pragma: no cover - no Django in a bare environment
    _LIVE_DB = False


class _Page(HTMLParser):
    """The facts the rules are about, read only from the page's main content."""

    VOID = {"input", "br", "img", "hr", "meta", "link"}

    def __init__(self, html: str):
        super().__init__()
        self.stack: list[tuple[str, dict]] = []
        self.controls: list[dict] = []
        self.label_for: set[str] = set()
        self.pres: list[tuple[dict, bool]] = []
        self.scrollers: list[dict] = []
        self.links: list[str] = []
        self.styles = 0
        self.feed(html)

    def _in_main(self) -> bool:
        return any(attrs.get("id") == "main-content" for _, attrs in self.stack)

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or "" for key, value in attrs}
        if self._in_main():
            if tag in ("input", "select", "textarea") and attrs.get("type") != "hidden":
                self.controls.append(attrs)
            if tag == "label":
                self.label_for.add(attrs.get("for", ""))
            if tag == "pre":
                closed = any(t == "details" and "open" not in a for t, a in self.stack)
                self.pres.append((attrs, closed))
            if "table-responsive" in attrs.get("class", ""):
                self.scrollers.append(attrs)
            if tag == "a":
                self.links.append(attrs.get("href", ""))
            if tag == "style" or "style" in attrs:
                self.styles += 1
        if tag not in self.VOID:
            self.stack.append((tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return


if not _LIVE_DB:
    # Visible, not silently absent: strict no-skip mode must notice the pages went untested.
    @pytest.mark.skip(reason="page and panel tests need a migrated PostgreSQL Nautobot")
    def test_pages_need_a_real_database():
        pass


if _LIVE_DB:
    from django.contrib.auth import get_user_model
    from django.contrib.contenttypes.models import ContentType
    from django.db import connection as db
    from django.test import Client, TestCase, override_settings
    from django.test.utils import CaptureQueriesContext
    from django.urls import resolve
    from nautobot.dcim.models import Device, DeviceType, Location, LocationType, Manufacturer
    from nautobot.extras.models import Role, Status
    from nautobot.users.models import ObjectPermission

    from forward_nautobot.integrations.forward.managed import (
        FORWARD_MANAGED_KEY,
        ensure_managed_custom_field,
    )
    from forward_nautobot.models import ForwardConnectionProfile
    from forward_nautobot.views import forward_panel_context

    PAGES = ("", "status/", "diagnostics/", "configuration/", "slices/devices/")
    HEADING = "Managed by the Forward sync."

    def _client(username, *grants):
        """A logged-in user holding ``(model, constraints)`` view permissions."""
        user = get_user_model().objects.create_user(username=username)
        for index, (model, constraints) in enumerate(grants):
            permission = ObjectPermission.objects.create(
                name=f"{username}-{index}", actions=["view"], constraints=constraints
            )
            permission.object_types.add(ContentType.objects.get_for_model(model))
            permission.users.add(user)
        client = Client()
        client.force_login(user)
        return client

    def _profiles():
        for name, failure in (("alpha", "query_failed"), ("bravo", "")):
            ForwardConnectionProfile.objects.create(
                name=name,
                base_url=f"https://{name}.example.com",
                password=f"{name}-secret",
                last_run_at="2026-06-10T12:00:00",
                last_failure=failure,
                last_snapshot_id=f"snap-{name}",
                last_support_bundle_json="{}",
                is_default=name == "alpha",
            )

    class PageRuleTests(TestCase):
        def setUp(self):
            _profiles()
            self.client = _client("reader", (ForwardConnectionProfile, None))

        def _page(self, path):
            response = self.client.get(f"/plugins/forward/{path}")
            self.assertEqual(response.status_code, 200, path)
            html = response.content.decode()
            self.assertIn('id="main-content"', html)
            self.assertNotIn("forward-shell", html)
            self.assertNotIn("secret", html.split('id="main-content"')[1].split("</main>")[0])
            return _Page(html)

        def test_pages_follow_the_layout_rules(self):
            for path in PAGES:
                page = self._page(path)
                self.assertEqual(page.styles, 0, path)
                for control in page.controls:
                    self.assertIn(control.get("id"), page.label_for, f"{path} {control}")
                for attrs, closed in page.pres:
                    self.assertTrue(closed, f"{path}: raw JSON outside a closed details")
                    self.assertEqual(attrs.get("tabindex"), "0", path)
                for attrs in page.scrollers:
                    self.assertEqual(attrs.get("tabindex"), "0", path)
                for link in page.links:
                    if link.startswith("/plugins/"):
                        resolve(link.split("?")[0])

        def test_the_raw_rows_and_the_form_are_actually_there(self):
            self.assertTrue(self._page("slices/devices/").pres)
            self.assertTrue(self._page("diagnostics/").pres)
            self.assertTrue(self._page("configuration/").controls)

        def test_status_leads_with_the_failure(self):
            html = self.client.get("/plugins/forward/status/").content.decode()
            main = html.split('id="main-content"')[1]
            self.assertLess(main.index("Last run failed"), main.index("Saved profiles"))
            self.assertIn("/plugins/forward/support-bundle/", main)

    class ObjectPanelTests(TestCase):
        def setUp(self):
            _profiles()
            ensure_managed_custom_field([Device, Location])
            location_type = LocationType.objects.create(name="Fixture site")
            location_type.content_types.add(ContentType.objects.get_for_model(Device))
            active = Status.objects.get(name="Active")
            for model in (Device, Location):
                active.content_types.add(ContentType.objects.get_for_model(model))
            role = Role.objects.create(name="Fixture role")
            role.content_types.add(ContentType.objects.get_for_model(Device))
            device_type = DeviceType.objects.create(
                manufacturer=Manufacturer.objects.create(name="Fixture maker"), model="M1"
            )
            self.objects = {}
            for managed in (True, False):
                label = "managed" if managed else "manual"
                location = Location.objects.create(
                    name=f"site-{label}", location_type=location_type, status=active
                )
                device = Device.objects.create(
                    name=f"device-{label}",
                    location=location,
                    device_type=device_type,
                    role=role,
                    status=active,
                )
                for obj in (location, device):
                    if managed:
                        obj.cf[FORWARD_MANAGED_KEY] = True
                        obj.save()
                    self.objects.setdefault(managed, []).append(obj)

        def _html(self, client, obj):
            response = client.get(obj.get_absolute_url())
            self.assertEqual(response.status_code, 200)
            return response.content.decode()

        def test_managed_objects_show_the_profiles_results_labelled_as_the_profiles(self):
            client = _client(
                "full", (Device, None), (Location, None), (ForwardConnectionProfile, None)
            )
            for obj in self.objects[True]:
                html = self._html(client, obj)
                self.assertIn(HEADING, html)
                self.assertIn("not recorded", html)
                self.assertIn("Profile's last snapshot", html)
                self.assertIn("snap-alpha", html)
                self.assertIn("query_failed", html)
                self.assertIn('href="/plugins/forward/status/"', html)

        def test_unmanaged_objects_show_nothing(self):
            client = _client(
                "full", (Device, None), (Location, None), (ForwardConnectionProfile, None)
            )
            for obj in self.objects[False]:
                html = self._html(client, obj)
                self.assertNotIn(HEADING, html)
                self.assertNotIn("snap-alpha", html)

        def test_without_profile_permission_no_profile_fact_is_shown(self):
            client = _client("devices-only", (Device, None), (Location, None))
            for obj in self.objects[True]:
                html = self._html(client, obj)
                self.assertIn(HEADING, html)
                for fact in (
                    "snap-alpha",
                    "snap-bravo",
                    "query_failed",
                    "/plugins/forward/status/",
                ):
                    self.assertNotIn(fact, html.split('id="main-content"')[1], fact)

        def test_profile_facts_are_restricted_to_permitted_rows(self):
            client = _client(
                "one-row",
                (Device, None),
                (Location, None),
                (ForwardConnectionProfile, {"name": "bravo"}),
            )
            for obj in self.objects[True]:
                html = self._html(client, obj)
                self.assertIn("snap-bravo", html)
                self.assertNotIn("snap-alpha", html)
                self.assertNotIn("query_failed", html)

        @override_settings(EXEMPT_VIEW_PERMISSIONS=["*"])
        def test_anonymous_gets_no_profile_fact_even_when_views_are_exempt(self):
            for obj in self.objects[True]:
                html = self._html(Client(), obj)
                self.assertIn(HEADING, html)
                main = html.split('id="main-content"')[1]
                for fact in ("snap-alpha", "snap-bravo", "query_failed", "alpha", "bravo"):
                    self.assertNotIn(fact, main, fact)

        def test_the_panel_reads_neither_passwords_nor_bundles(self):
            _client("reader", (ForwardConnectionProfile, None))
            user = get_user_model().objects.get(username="reader")
            with CaptureQueriesContext(db) as captured:
                context = forward_panel_context(user)
            self.assertEqual([p["name"] for p in context["profiles"]], ["alpha", "bravo"])
            sql = " ".join(query["sql"] for query in captured.captured_queries)
            self.assertIn("last_snapshot_id", sql)
            self.assertNotIn('forwardconnectionprofile"."password"', sql)
            self.assertNotIn("last_support_bundle", sql)

        def test_markup_in_profile_data_is_escaped(self):
            name = '<script>alert("name")</script>'
            failure = "<img src=x onerror=alert(1)>"
            ForwardConnectionProfile.objects.filter(name="alpha").update(
                name=name, last_failure=failure
            )
            client = _client(
                "full", (Device, None), (Location, None), (ForwardConnectionProfile, None)
            )
            pages = ["/plugins/forward/status/", "/plugins/forward/configuration/"]
            pages += [obj.get_absolute_url() for obj in self.objects[True]]
            for url in pages:
                html = client.get(url).content.decode()
                self.assertNotIn(name, html, url)
                self.assertNotIn(failure, html, url)
                self.assertIn("&lt;script&gt;alert(", html, url)
                self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html, url)
