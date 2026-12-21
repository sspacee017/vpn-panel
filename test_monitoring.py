"""Monitoring, onboarding and recovery without a live SSH host."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import connections
import monitoring
import panel
from test_panel import reading, server


class MonitoringTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "panel.sqlite"
        self.p = panel.Panel(self.path)
        self.addCleanup(self.p.db.close)
        self.sid = self.p.configure(server("nl"))["id"]
        self.q = dict(server=self.sid)
        self.now = panel.clock() // 60 * 60

    def record(self, t, cpu, down=None):
        load = dict(
            cpu=dict(percent=cpu),
            memory=dict(percent=40),
            disk=dict(percent=10),
            network=dict(down=down, up=None),
        )
        monitoring.record(self.p.db, self.sid, load, self.now + t, panel.event)

    def test_hour_peaks_ignore_missing_samples_and_preserve_gaps(self):
        self.record(-3600, 40)
        self.record(-3540, 30)
        self.record(0, None, 600)
        self.record(10, 70, 50)
        self.record(20, 15)
        points = monitoring.series(self.p.db, self.sid, self.now + 40)["points"]
        self.assertEqual([p["cpu"] for p in points], [30, 70])
        self.assertEqual(points[-1]["down"], 600)
        self.assertIsNone(points[-1]["up"])

    def test_alert_hysteresis_per_server(self):
        other = self.p.configure(server("de"))["id"]
        for i, cpu in enumerate([84, 85, 90, None, 80]):
            self.record(i, cpu)
        self.assertEqual(monitoring.warnings(self.p.db, self.sid), ["Процессор"])
        self.assertFalse(monitoring.warnings(self.p.db, other))
        self.record(7, 79.9)
        self.assertFalse(monitoring.warnings(self.p.db, self.sid))
        events = self.p.read("/api/events", self.q)["events"]
        self.assertEqual([e["code"] for e in events], ["limit_clear", "limit_high"])

    def test_cannot_save_same_endpoint_under_alias_with_tag(self):
        for host in ("NL.example.org", "nl.example.org."):
            with self.assertRaisesRegex(connections.Problem, "duplicate"):
                self.p.configure(dict(server("other"), host=host, tag="vpn"))
        self.assertEqual(len(self.p.nodes()), 1)

    def test_distinct_named_inbounds(self):
        self.p.configure(dict(server("nl"), id=self.sid, tag="one"))
        self.p.configure(dict(server("other"), host="nl.example.org", tag="two"))
        self.assertEqual(len(self.p.nodes()), 2)

    def test_rename_keeps_last_reading_and_rejects_stale_removal(self):
        old = self.p.nodes()[self.sid]
        with self.p.transaction() as db:
            db.execute("UPDATE nodes SET updated=?", (panel.clock(),))
        result = self.p.configure(dict(old, operation="save", name="New"))
        self.assertEqual(result["id"], self.sid)
        with self.assertRaisesRegex(connections.Problem, "conflict"):
            self.p.configure(dict(old, operation="remove"))
        restored = panel.Panel(self.path)
        self.addCleanup(restored.db.close)
        saved = restored.nodes()[self.sid]
        self.assertEqual(saved["name"], "New")
        self.assertTrue(saved["online"])

    def pending_add(self):
        token = "panel-" + "a" * 24
        route = next(iter(connections.routes(self.p.nodes()[self.sid])))
        args = dict(operation="add", id=token, confirmed=True, name="Phone", route=route)
        with patch("connections.request", side_effect=connections.Problem("ssh")):
            with self.assertRaisesRegex(connections.Problem, "ssh"):
                self.p.write("/api/provision", self.q, args)
        self.assertEqual(len(self.p.read("/api/managed", self.q)["profiles"]), 1)
        return token

    def test_lost_reply_reconciled_after_poll(self):
        token = self.pending_add()
        data = reading(0, 0)
        data["profiles"][0]["name"] = token
        data["raw"] = {}
        load = dict(cpu=dict(percent=None), memory=dict(percent=30), disk=dict(percent=50), network=None)
        with patch("connections.request", return_value=data), patch("panel.metrics", return_value=load):
            self.p.sync(self.sid)
        state = self.p.read("/api/managed", self.q)
        self.assertEqual(state["profiles"], [])
        self.assertEqual(state["editable"][0]["name"], "Phone")
        with patch("connections.request", side_effect=connections.Problem("ssh")):
            self.p.sync(self.sid)
        node = self.p.read("/api/server-load", self.q)["servers"][0]
        self.assertIsNone(node["load"])
        self.assertEqual(node["history"]["points"][-1]["memory"], 30)

    def test_repeated_request_retrieves_existing_link_without_restart(self):
        token = self.pending_add()
        args = dict(operation="add", id=token, confirmed=True)
        result = dict(key="same", credential="00000000-0000-4000-8000-000000000001")
        with patch("connections.request", return_value=result) as request:
            link = self.p.write("/api/provision", self.q, args)
            self.assertEqual(self.p.write("/api/provision", self.q, args), link)
            self.assertEqual([call.args[1] for call in request.call_args_list], ["add", "link"])
        self.assertEqual(len(self.p.read("/api/managed", self.q)["editable"]), 1)

    def test_dismiss_is_local_only(self):
        token = self.pending_add()
        with patch("connections.request") as request:
            self.p.write("/api/provision", self.q, dict(operation="dismiss", id=token))
            request.assert_not_called()
        self.assertFalse(self.p.read("/api/managed", self.q)["profiles"])

    def test_check_does_not_save_or_require_existing_profiles(self):
        data = dict(stats=True, profiles=[])
        with patch("connections.request", return_value=data):
            result = self.p.configure(dict(server("de"), operation="check"))
        self.assertEqual(result, dict(count=0, stats=True))
        self.assertEqual(list(self.p.nodes()), [self.sid])
