"""Comparison windows, coverage and per-server traffic forecasts (in memory)."""

import sqlite3
import unittest
from datetime import datetime, timezone

import analytics
import history
import monitoring
from analytics import DAY
from connections import Problem

GIB = 2**30


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(history.SCHEMA + monitoring.SCHEMA + analytics.SCHEMA)
        self.now = int(datetime(2024, 2, 20, 12, 0, tzinfo=timezone.utc).timestamp())
        self.today = self.now // DAY * DAY
        self.nodes = {
            "de": dict(name="DE", online=True, issue=None, revision="a"),
            "nl": dict(name="NL", online=False, issue="Нет замера", revision="b"),
        }
        self.db.executemany("INSERT INTO nodes(sid) VALUES(?)", [(sid,) for sid in self.nodes])

    def add(self, sid, minute, value):
        self.db.execute(
            "INSERT INTO host_minutes VALUES(?,?,?,?,?,?,?)",
            (sid, self.now + minute * 60, value, 20, 30, value, 400),
        )

    def forecast(self, sid="de", now=None):
        data = analytics.read(self.db, {sid: self.nodes[sid]}, {}, now or self.now)
        return data["servers"][0]["forecast"]

    def budget(self, gib, revision="a"):
        body = dict(operation="budget", revision=revision, gib=gib)
        return analytics.write(self.db, {"de": self.nodes["de"]}, body, self.now)["forecast"]

    def day(self, days_ago, volume=GIB, minutes=1440):
        self.db.executemany(
            "INSERT INTO samples VALUES(?,?,?,?,?)",
            [
                ("de", "de.p", self.today - days_ago * DAY + i * 60, volume if i == 0 else 0, 0)
                for i in range(minutes)
            ],
        )

    def test_scoped_gaps_zeroes_and_edges(self):
        for offset, cpu in [(-60, 99), (-59, 22), (-1, 0), (0, None), (1, 95)]:
            self.add("de", offset, cpu)
        self.add("nl", -59, 10)
        de, nl = analytics.read(self.db, self.nodes, dict(period="hour"), self.now)["servers"]
        self.assertEqual(de["values"], [22] + [None] * 57 + [0, None])
        self.assertEqual(nl["values"], [10] + [None] * 59)
        self.assertFalse(nl["online"])
        self.assertEqual(nl["minutes"][0], 1)
        self.assertEqual(de["minutes"][-1], 0)

    def test_aggregate_maxima_and_partial_coverage(self):
        self.add("de", -1, 3)
        self.add("de", -2, 5)
        self.add("de", -16, 7)
        data = analytics.read(self.db, self.nodes, dict(metric="down"), self.now)
        self.assertEqual(data["step"], 900)
        self.assertEqual(data["servers"][0]["values"][-3:], [7, 5, None])
        self.assertEqual(data["servers"][0]["minutes"][-3:], [1, 2, 0])
        for period in ("week", "month"):
            network = analytics.read(self.db, self.nodes, dict(period=period, metric="up"), self.now)
            self.assertEqual(network["servers"][0]["values"][-2], 400)

    def test_invalid_args_and_stale_settings(self):
        for q in (dict(period="year"), dict(metric="unknown")):
            with self.assertRaises(Problem):
                analytics.read(self.db, self.nodes, q, self.now)
        for gib in (False, 0, 1.5, -1, 1000001, "5"):
            with self.assertRaises(Problem):
                self.budget(gib)
        with self.assertRaisesRegex(Problem, "conflict"):
            self.budget(5, "old")
        with self.assertRaises(Problem):
            analytics.write(self.db, self.nodes, dict(operation="budget", gib=5), self.now)

    def test_no_samples_not_zero_and_budget_scope(self):
        self.assertIsNone(self.forecast()["observed"])
        self.assertEqual(self.budget(5)["gib"], 5)
        self.assertIsNone(self.forecast("nl")["gib"])
        self.assertIsNone(self.budget(None)["gib"])
        self.day(1, 0)
        self.assertEqual(self.forecast()["observed"], 0)
        self.assertIsNone(self.forecast()["projected"])

    def test_month_projection_minute_coverage_and_leap_day(self):
        self.day(1)
        self.day(2)
        self.day(3, 3 * GIB, 1295)
        self.assertIsNone(self.forecast()["projected"])
        self.day(4, GIB, 1296)
        self.day(0, GIB // 2, 721)
        self.db.execute(
            "INSERT INTO samples VALUES(?,?,?,?,?)", ("de", "de.second", self.today, 0, GIB // 2)
        )
        self.db.execute("INSERT INTO samples VALUES(?,?,?,?,?)", ("de", "de.second", self.now, 0, GIB))
        f = self.budget(8)
        self.assertEqual(f["days"], 3)
        self.assertEqual(f["daily_rate"], GIB)
        self.assertEqual(f["observed"], 7 * GIB)
        self.assertEqual(f["projected"], 16.5 * GIB)
        self.assertEqual(f["exhaust"], self.now + DAY)
        self.assertEqual(f["minutes"], 2 * 1440 + 1295 + 1296 + 720)
        self.assertEqual(f["end"] - f["first"], 29 * DAY)

    def test_archive_survives_pruning_without_double_count(self):
        self.day(1)
        self.day(2)
        self.day(3)
        self.day(0, 0, 1)
        before = self.forecast()
        analytics.archive(self.db, self.now)
        analytics.archive(self.db, self.now)
        self.assertEqual(self.forecast(), before)
        self.db.execute("DELETE FROM samples WHERE time<?", (self.today,))
        self.assertEqual(self.forecast(), before)
        self.budget(3)
        analytics.detach(self.db, "de")
        self.assertIsNone(self.forecast()["gib"])
        self.assertEqual(self.forecast()["observed"], 0)

    def test_month_boundary_observations_and_recent_history(self):
        march = self.today + 10 * DAY
        for offset in range(1, 4):
            self.day(offset - 10)
        f = self.forecast(now=march)
        self.assertEqual(f["days"], 3)
        self.assertIsNone(f["observed"])
        self.assertEqual(f["projected"], 31 * GIB)
        self.assertIsNone(self.forecast(now=march + DAY)["projected"])
