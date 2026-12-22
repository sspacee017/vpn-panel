"""Public read-only subscription delivery and administrator controls."""

import base64
import http.client
import json
import threading
import unittest
import uuid
from unittest.mock import patch

import connections
import panel
import subscriptions
from test_panel import server


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.p = panel.Panel(":memory:")
        self.addCleanup(self.p.db.close)
        self.p.feed_origin = "https://feed.example.org"
        self.now = panel.clock()
        self.dest = []
        for name in ("nl", "de"):
            sid = self.p.configure(server(name))["id"]
            key = sid + ".same"
            with self.p.transaction() as db:
                db.execute("UPDATE nodes SET updated=? WHERE sid=?", (self.now, sid))
                db.execute(
                    "INSERT INTO profiles(sid,id,original,state,measured) VALUES(?,?,?,'ok',?)",
                    (sid, key, "A", self.now),
                )
            self.p.feed_cache[sid] = {"same": str(uuid.uuid4())}
            route = self.p.read("/api/managed", dict(server=sid))["routes"][0]["id"]
            self.dest.append(dict(sid=sid, profile=key, route=route, label=name))
        self.create = dict(title="A", slots=2, destinations=self.dest)
        self.action("save", **self.create)
        self.token = self.action("link")["url"].split("/")[-1]

    def action(self, op, **kw):
        items = self.p.read("/api/subscriptions", {})["subscriptions"]
        body = dict(operation=op, **kw)
        if items:
            body.update(id=items[0]["id"], version=items[0]["version"])
        return self.p.write("/api/subscriptions", {}, body)

    def item(self):
        return self.p.read("/api/subscriptions", {})["subscriptions"][0]

    def read_feed(self, device="abc"):
        return (
            base64.b64decode(subscriptions.deliver(self.p, self.token, device, self.now))
            .decode()
            .splitlines()
        )

    def test_create_edit_and_rotate(self):
        self.assertNotIn(self.token, json.dumps(self.item()))
        with patch("connections.request") as ssh:
            links = self.read_feed()
            ssh.assert_not_called()
        self.assertEqual(len(links), 2)
        self.assertIn("@nl.example.org", links[0])
        self.assertIn("@de.example.org", links[1])
        self.assertEqual(self.action("export")["text"].splitlines(), links)
        self.action("save", title="B", slots=2, destinations=self.dest[1:])
        self.assertEqual(self.read_feed(), links[1:])
        self.action("rotate")
        with self.assertRaisesRegex(connections.Problem, "denied"):
            self.read_feed()
        self.token = self.action("link")["url"].split("/")[-1]
        self.assertEqual(self.read_feed(), links[1:])

    def test_no_server_mixup_or_partial_update(self):
        edited = [self.dest[0], dict(self.dest[1], profile=self.dest[0]["profile"])]
        with self.assertRaisesRegex(connections.Problem, "not_active"):
            self.action("save", title="B", slots=2, destinations=edited)
        self.assertEqual(self.item()["title"], "A")
        self.assertEqual(len(self.read_feed()), 2)

    def test_stale_update_rejected(self):
        item = self.item()
        self.action("pause")
        with self.assertRaisesRegex(connections.Problem, "conflict"):
            self.p.write(
                "/api/subscriptions",
                {},
                dict(operation="delete", id=item["id"], version=item["version"]),
            )
        self.assertFalse(self.item()["enabled"])

    def test_devices_limits_and_bans(self):
        self.read_feed("abc")
        self.read_feed("abc")
        dev = self.item()["devices"][0]
        self.assertNotIn("abc", dev["label"][:-6])
        self.action("rename", device=dev["id"], label="Phone")
        self.assertEqual(self.item()["devices"][0]["label"], "Phone")
        self.read_feed("xyz")
        self.assertEqual(len(self.item()["devices"]), 2)
        for header in (None, "invalid value", "c" * 257, "other"):
            with self.assertRaisesRegex(connections.Problem, "denied"):
                self.read_feed(header)
        with self.assertRaisesRegex(connections.Problem, "slots"):
            self.action("save", **dict(self.create, slots=1))
        self.action("block", device=dev["id"])
        with self.assertRaisesRegex(connections.Problem, "denied"):
            self.read_feed("abc")
        self.read_feed("other")
        with self.assertRaisesRegex(connections.Problem, "slots"):
            self.action("allow", device=dev["id"])
        self.action("forget", device=dev["id"])
        self.assertEqual(len(self.item()["devices"]), 2)

    def test_unlimited_clients_without_hwid(self):
        self.action("save", **dict(self.create, slots=0))
        self.assertEqual(len(self.read_feed(None)), 2)
        self.assertEqual(self.item()["devices"], [])

    def test_pause_resume_delete(self):
        self.action("pause")
        self.assertEqual(subscriptions.keys(self.p.db, self.dest[0]["sid"]), [])
        with self.assertRaisesRegex(connections.Problem, "denied"):
            self.read_feed()
        self.action("resume")
        self.assertEqual(len(self.read_feed()), 2)
        self.action("delete")
        for table in ("devices", "subscriptions", "destinations"):
            self.assertFalse(self.p.db.execute("SELECT * FROM " + table).fetchall())
        self.assertEqual(len(self.p.nodes()), 2)
        with self.assertRaisesRegex(connections.Problem, "denied"):
            self.read_feed()

    def test_expired_paused_or_missing_route_not_delivered(self):
        first = self.dest[0]
        self.p.db.execute(
            "INSERT INTO profile_access(id,expires) VALUES(?,?)", (first["profile"], self.now)
        )
        self.assertEqual(len(self.read_feed()), 1)
        self.p.db.execute("UPDATE profile_access SET expires=NULL, paused=1")
        self.assertEqual(len(self.read_feed()), 1)
        self.p.configure(dict(server("de"), id=self.dest[1]["sid"], routes=""))
        with self.assertRaisesRegex(connections.Problem, "unavailable"):
            self.read_feed("new")
        self.assertEqual(len(self.item()["devices"]), 1)

    def test_detach_removes_only_selected_node(self):
        first = self.dest[0]
        self.p.configure(dict(id=first["sid"], operation="remove"))
        self.assertEqual(len(self.item()["destinations"]), 1)
        self.assertNotIn(first["sid"], self.p.feed_cache)
        self.assertIn("@de.example.org", self.read_feed()[0])

    def test_credentials_not_in_database_or_listing(self):
        db = "\n".join(self.p.db.iterdump())
        self.read_feed("private-device-pattern")
        for cache in self.p.feed_cache.values():
            self.assertNotIn(cache["same"], db)
            self.assertNotIn(cache["same"], json.dumps(self.p.read("/api/subscriptions", {})))
        self.assertNotIn("private-device-pattern", "\n".join(self.p.db.iterdump()))

    def test_origin_requires_https(self):
        for url in (
            "http://example.org",
            "https://u@host",
            "https://example.org/feeds",
            "//example.org",
            "https://host:0",
            "https://host?key=1",
            "https://a\\b",
        ):
            with self.assertRaises(ValueError):
                subscriptions.origin(url)
        self.assertEqual(
            subscriptions.origin("https://FEED.example.org:8443/"), "https://feed.example.org:8443"
        )

    def test_dedicated_listener_excludes_admin_endpoints(self):
        with panel.ThreadingHTTPServer(("127.0.0.1", 0), subscriptions.FeedHandler) as httpd:
            httpd.panel = self.p
            threading.Thread(target=httpd.serve_forever, daemon=True).start()

            def get(path, headers=None):
                client = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=4)
                client.request("GET", path, headers=headers or {})
                r = client.getresponse()
                data = r.read()
                client.close()
                self.assertIn("no-store", r.getheader("Cache-Control"))
                return r.status, data

            try:
                path = "/sub/" + self.token
                for url in (
                    "/",
                    "/api/servers",
                    "/api/dashboard",
                    "/api/subscriptions",
                    path,
                    path + "?test",
                    "/sub/" + "x" * 43,
                ):
                    self.assertEqual(get(url), (404, b""))
                status, data = get(path, {"X-HWID": "aaa"})
                self.assertEqual(status, 200)
                self.assertEqual(len(base64.b64decode(data).splitlines()), 2)
                self.p.feed_cache.clear()
                self.assertEqual(get(path, {"X-HWID": "aaa"}), (503, b""))
            finally:
                httpd.shutdown()
