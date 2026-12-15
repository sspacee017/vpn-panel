"""Offline regression tests. No SSH or external network access."""

import http.client
import json
import subprocess
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import connections
import history
import panel
import remote
from connections import Problem


def server(name):
    return dict(
        name=name,
        host=name + ".example.org",
        user="operator",
        port="22",
        config="/etc/xray/config.json",
        binary="/usr/local/bin/xray",
        tag="",
        unit="xray.service",
        operation="save",
        routes="TLS | vless://{id}@" + name + ".example.org:443?security=tls",
    )


def reading(down, up, generation="a"):
    return dict(
        profiles=[dict(key="same", name="Anna", down=down, up=up, state="ok")],
        generation=generation,
        transport="TLS",
    )


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.p = panel.Panel(":memory:")
        self.addCleanup(self.p.db.close)
        self.a, self.b = [self.p.configure(server(n))["id"] for n in ("de", "nl")]
        self.now = panel.clock()
        with self.p.transaction() as db:
            db.execute("UPDATE nodes SET updated=?", (self.now,))
            for sid, volume in ((self.a, 100), (self.b, 200)):
                history.record(db, sid, reading(1, 1), self.now - 10)
                history.record(db, sid, reading(1 + volume, 21), self.now)

    def test_scoped_totals_directions_and_rates(self):
        for period in ("hour", "day", "week"):
            view = self.p.read("/api/dashboard", dict(period=period))
            self.assertEqual(view["total"], 340)
            self.assertEqual(view["rate"], 34)
            self.assertEqual(view["chart"][-1], [40, 300])
            self.assertTrue(all(r["recent"] for r in view["profiles"]))
            self.assertEqual(self.p.read("/api/dashboard", dict(server=self.a))["total"], 120)
            self.assertEqual(self.p.read("/api/dashboard", dict(profile=self.b + ".same"))["total"], 220)

    def test_offline_preserves_history_excludes_rate(self):
        with patch("connections.request", side_effect=Problem("ssh")):
            self.p.sync(self.a)
        view = self.p.read("/api/dashboard", {})
        self.assertEqual(view["health"]["online"], 1)
        self.assertEqual(view["total"], 340)
        self.assertEqual(view["rate"], 22)
        self.assertEqual(len(self.p.read("/api/events", dict(server=self.b))["events"]), 0)
        self.assertEqual(
            self.p.read("/api/events", dict(server=self.a))["events"][0]["code"], "collection_lost"
        )

    def test_xray_failure_still_reports_host_metrics(self):
        raw = dict(
            time=self.now,
            uptime=42,
            cores=2,
            load=[1, 1, 1],
            network=None,
            memory=dict(total=100, available=60, swap_total=0, swap_free=0),
            disk=dict(total=100, available=50, free=55),
        )
        with patch("connections.request", return_value=dict(raw=raw, xray_error=True)):
            self.p.sync(self.a)
        node = self.p.read("/api/server-load", dict(server=self.a))["servers"][0]
        self.assertEqual(node["load"]["memory"]["percent"], 40)
        self.assertTrue(node["issue"])
        self.assertIsNone(self.p.read("/api/dashboard", dict(server=self.a))["rate"])

    def test_counter_reset_and_gap(self):
        for when, data in [
            (1, reading(201, 500, "b")),
            (2, reading(0, 0, "b")),
            (150, reading(2000, 2000, "b")),
        ]:
            history.record(self.p.db, self.a, data, self.now + when)
        self.assertEqual(
            self.p.db.execute("SELECT sum(down) FROM samples WHERE sid=?", (self.a,)).fetchone()[0], 100
        )

    def test_no_cross_server_write(self):
        with patch("connections.request") as request:
            for sid in ("all", self.b):
                with self.assertRaises(Problem):
                    self.p.write(
                        "/api/profile",
                        dict(server=sid),
                        dict(operation="delete", id=self.a + ".same", confirmed=True),
                    )
            request.assert_not_called()

    def test_rename_and_disconnect(self):
        self.p.write(
            "/api/profile", dict(server=self.a), dict(operation="edit", id=self.a + ".same", name="A")
        )
        self.assertEqual(
            self.p.read("/api/dashboard", dict(server=self.b))["profiles"][0]["name"], "Anna"
        )
        self.p.configure(dict(operation="remove", id=self.a))
        self.assertEqual(self.p.read("/api/dashboard", {})["total"], 220)

    def test_retry_uses_only_selected_host(self):
        route = self.p.read("/api/managed", dict(server=self.a))["routes"][0]["id"]
        payload = dict(id="panel-" + "a" * 24, operation="add", route=route, name="Test", confirmed=True)
        with patch("connections.request", side_effect=Problem("ssh")):
            with self.assertRaises(Problem):
                self.p.write("/api/provision", dict(server=self.a), payload)
        self.assertFalse(self.p.read("/api/managed", dict(server=self.b))["profiles"])
        with patch(
            "connections.request", return_value=dict(credential=str(uuid.uuid4()), key="new")
        ) as request:
            del payload["name"], payload["route"]
            link = self.p.write("/api/provision", dict(server=self.a), payload)
            self.assertIn("@de.example.org", link)
            self.assertEqual(request.call_args.args[0]["id"], self.a)
        self.assertFalse(self.p.read("/api/managed", dict(server=self.a))["profiles"])

    def test_duplicates_and_bad_hosts(self):
        for body in (
            server("de"),
            dict(server("other"), host="-V"),
            dict(server("other"), unit="-a.service"),
            dict(server("other"), routes="TLS | vless://secret@example.org:443"),
        ):
            with self.assertRaises(Problem):
                self.p.configure(body)

    def test_history_and_pagination(self):
        with self.p.transaction() as db:
            for i in range(45):
                panel.event(db, self.b, "diagnostic", "route_checked", str(i))
            db.execute(
                "INSERT INTO samples VALUES(?,?,?,?,?)",
                (self.b, self.b + ".same", self.now - 86400, 37, 2),
            )
            db.execute(
                "INSERT INTO samples VALUES(?,?,?,?,?)",
                (self.a, self.a + ".same", self.now - 86400, 27, 3),
            )
            start = self.now // 86400 * 86400
            db.execute(
                "INSERT INTO samples VALUES(?,?,?,?,?)",
                (self.b, self.b + ".same", start - 86400 + 123, 7, 2),
            )
            self.assertEqual(
                history.comparison(db, self.p.nodes(self.b), "day", start + 124)["previous"]["down"],
                44 if self.now - start < 124 else 7,
            )
        response = self.p.read("/api/events", dict(server=self.b, category="diagnostic"))
        self.assertEqual(len(response["events"]), 40)
        self.assertEqual(len(self.p.read("/api/events", dict(before=response["next"]))["events"]), 5)

    def test_request_program_and_key_policy(self):
        with patch("connections.subprocess.run") as run:
            run.return_value.stdout = b"{}"
            for op in ("diagnostic", "snapshot", "link"):
                connections.request(connections.settings(server("nl")), op)
                compile(run.call_args.kwargs["input"], "remote", "exec")
                self.assertIn("-oStrictHostKeyChecking=yes", run.call_args.args[0])
                self.assertEqual(run.call_args.args[0][-2], "nl.example.org")


class RemoteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.json"
        self.data = json.dumps(
            {"inbounds": [{"protocol": "vless", "port": 443, "settings": {"clients": []}}]}
        ).encode()
        self.path.write_bytes(self.data)
        self.server = dict(server("nl"), config=str(self.path))

    def test_validation_failure_never_installs(self):
        with (
            patch("remote.run", side_effect=subprocess.CalledProcessError(1, "test")),
            patch("remote.restart") as restart,
        ):
            result = remote.execute(self.server, "add", dict(email="panel-test", flow=""))
            self.assertEqual(result["error"], "validation")
            self.assertEqual(self.path.read_bytes(), self.data)
            restart.assert_not_called()

    def test_failed_restart_restores_original(self):
        with patch("remote.run"), patch("remote.restart", side_effect=[TimeoutError(), None]) as restart:
            result = remote.execute(self.server, "add", dict(email="panel-test", flow=""))
            self.assertEqual(result["error"], "rolled_back")
            self.assertEqual(self.path.read_bytes(), self.data)
            self.assertEqual(restart.call_count, 2)

    def test_create_retry_link_delete(self):
        with patch("remote.run"), patch("remote.restart") as restart:
            args = dict(email="panel-test", flow="")
            row = remote.execute(self.server, "add", args)
            self.assertEqual(remote.execute(self.server, "add", args), row)
            self.assertEqual(remote.execute(self.server, "link", row), row)
            self.assertEqual(remote.execute(self.server, "delete", row), {})
            self.assertEqual(json.loads(self.path.read_bytes()), json.loads(self.data))
            self.assertEqual(restart.call_count, 2)


class HttpTest(unittest.TestCase):
    def test_access_and_demo(self):
        with panel.ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler) as httpd:
            httpd.auth = b"Basic test"
            httpd.panel = panel.Panel(None, demo=True)
            self.addCleanup(httpd.panel.db.close)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            client = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)

            def status(path, method="GET", **headers):
                client.request(method, path, headers=headers, body=b"{}")
                res = client.getresponse()
                res.read()
                return res.status

            try:
                self.assertEqual(status("/api/dashboard"), 401)
                self.assertEqual(status("/", Host="example.org"), 403)
                self.assertEqual(status("/api/dashboard", Authorization="Basic test"), 200)
                self.assertEqual(status("/api/profile", "POST", Authorization="Basic test"), 403)
                self.assertEqual(status("/../panel.py", Authorization="Basic test"), 404)
                self.assertEqual(len(httpd.panel.read("/api/server-load", {})["servers"]), 3)
                with patch("connections.request") as req:
                    with self.assertRaises(Problem):
                        httpd.panel.configure(dict(operation="check"))
                    req.assert_not_called()
            finally:
                client.close()
                httpd.shutdown()
