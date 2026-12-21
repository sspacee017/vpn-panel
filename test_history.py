"""Offline regression checks for counters, chart windows and aggregate coverage."""

import sqlite3
import unittest

import history

# 2024-01-01 00:00 UTC, a Monday.
START = 1704067200


def snapshot(*pairs, generation="a"):
    return {
        "profiles": [
            {
                "key": str(i),
                "name": "Anna",
                "state": "ok",
                "down": down,
                "up": up,
            }
            for i, (down, up) in enumerate(pairs)
        ],
        "transport": "TLS",
        "generation": generation,
    }


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(history.SCHEMA)
        self.nodes = {
            k: {"name": k, "online": True, "time": START + 10, "issue": None} for k in ("nl", "de")
        }

    def view(self, offset=10, selection="all", period="hour"):
        return history.dashboard(self.db, self.nodes, period, selection, START + offset)

    def test_scoped_profile_and_fleet_totals(self):
        for sid, value in (("nl", 100), ("de", 300)):
            history.record(self.db, sid, snapshot((0, 0), (10, 20)), START)
            history.record(self.db, sid, snapshot((value, 20), (10, 20)), START + 10)
        data = self.view()
        self.assertEqual(data["rate_down"], 40)
        self.assertEqual(data["rate_up"], 4)
        self.assertEqual(data["rate"], 44)
        self.assertEqual([s["total"] for s in data["by_server"]], [120, 320])
        self.assertEqual([s["recent"] for s in data["by_server"]], [1, 1])
        selected = self.view(selection="nl.0")
        self.assertEqual(selected["total"], 120)
        self.assertEqual(selected["chart"][-1], [20, 100])
        self.assertEqual(selected["rate_down"], 10)
        self.assertEqual(selected["rate_up"], 2)
        self.assertEqual(selected["by_server"], data["by_server"])
        self.assertEqual(self.view(selection="nl.1")["rate"], 0)

    def test_offline_and_stale_stop_contributing_speed(self):
        for sid in self.nodes:
            history.record(self.db, sid, snapshot((0, 0)), START)
            history.record(self.db, sid, snapshot((100, 20)), START + 10)
        self.nodes["nl"]["online"] = False
        view = self.view()
        self.assertEqual(view["rate"], 12)
        self.assertEqual(view["rate_up"], 2)
        self.assertEqual(view["total"], 240)
        self.assertIsNone(view["by_server"][0]["rate"])
        self.assertEqual(view["by_server"][0]["recent"], 0)
        self.assertIsNone(self.view(offset=56)["rate"])
        self.assertEqual(self.view(offset=56)["by_server"][1]["measured"], 0)
        self.assertIsNone(self.view(offset=9)["rate"])

    def test_deleted_profile_retains_usage_but_no_live_speed(self):
        history.record(self.db, "nl", snapshot((0, 0)), START)
        history.record(self.db, "nl", snapshot((100, 50)), START + 10)
        history.record(self.db, "nl", snapshot(), START + 20)
        view = self.view(offset=20)
        self.assertEqual(view["profiles"], [])
        self.assertEqual(view["total"], 150)
        self.assertEqual(view["by_server"][0]["total"], 150)
        self.assertIsNone(view["by_server"][1]["total"])
        self.assertIsNone(view["rate_down"])
        history.record(self.db, "nl", snapshot((999, 999)), START + 30)
        self.assertEqual(self.view(offset=30)["total"], 150)

    def test_upgrade_preserves_old_records_and_aliases(self):
        self.db.execute("DROP TABLE profile_rates")
        self.db.execute(
            """INSERT INTO profiles
        (sid,id,name,original,state,measured,seen,generation,down,up,rate)
        VALUES ('nl','nl.0','Alias','Anna','ok',?,?,'a',100,20,12)""",
            (START, START),
        )
        self.db.execute("INSERT INTO samples VALUES('nl','nl.0',?,100,20)", (START,))
        self.db.executescript(history.SCHEMA)
        self.db.executescript(history.SCHEMA)
        self.assertEqual(self.view()["rate"], 12)
        self.assertIsNone(self.view()["rate_down"])
        history.record(self.db, "nl", snapshot((300, 70)), START + 10)
        view = self.view()
        self.assertEqual(view["profiles"][0]["name"], "Alias")
        self.assertEqual(view["total"], 370)
        self.assertEqual(view["rate_down"], 20)
        self.assertEqual(view["rate_up"], 5)

    def test_remote_interval_excludes_network_jitter_and_reboots(self):
        old = {"monotonic": 100.5, "boot_id": "boot-a"}
        current = {"monotonic": 108.0, "boot_id": "boot-a"}
        history.record(self.db, "nl", snapshot((0, 0)), START)
        data = snapshot((75, 15))
        data["raw"] = current
        history.record(self.db, "nl", data, START + 10, previous_raw=old)
        self.assertEqual(self.view()["rate_down"], 10)
        self.assertEqual(self.view()["rate_up"], 2)
        for raw in [
            {"monotonic": 118.0, "boot_id": "boot-b"},
            {"monotonic": 13.0, "boot_id": "boot-a"},
            {"monotonic": 156.0, "boot_id": "boot-a"},
        ]:
            with self.subTest(raw=raw):
                history.record(self.db, "nl", data, START + 11)
                updated = snapshot((150, 30))
                updated["raw"] = raw
                history.record(self.db, "nl", updated, START + 20, previous_raw=current)
                self.assertIsNone(self.view(offset=20)["rate"])
                self.assertEqual(self.view(offset=20)["total"], 90)

    def test_same_second_refresh_keeps_cumulative_bytes(self):
        history.record(self.db, "nl", snapshot((0, 0)), START)
        history.record(self.db, "nl", snapshot((5, 7)), START)
        history.record(self.db, "nl", snapshot((100, 20)), START + 10)
        self.assertEqual(self.view()["total"], 120)
        self.assertEqual(self.view()["rate"], 12)

    def test_bad_readings_and_resets_never_generate_spikes(self):
        for offset, pair in enumerate([(0, 0), (None, 100), (100, 100), (-1, 10), (500, 500), (1, 1)]):
            history.record(self.db, "nl", snapshot(pair), START + offset)
            self.assertIsNone(self.view(offset=offset)["total"])
        history.record(self.db, "nl", snapshot((100, 100), generation="b"), START + 10)
        history.record(self.db, "nl", snapshot((200, 200), generation="b"), START + 56)
        self.assertIsNone(self.view(offset=56)["total"])
        history.record(self.db, "nl", snapshot((201, 205), generation="b"), START + 66)
        self.assertEqual(self.view(offset=66)["total"], 6)

    def test_chart_boundaries_are_inclusive_only_for_requested_minutes(self):
        for period, count, step in [("hour", 60, 60), ("day", 96, 900), ("week", 168, 3600)]:
            with self.subTest(period=period):
                self.db.execute("DELETE FROM samples")
                start = START - count * step + 60
                self.db.executemany(
                    "INSERT INTO samples VALUES('nl','nl.0',?,1,2)",
                    [(t,) for t in (start - 60, start, START, START + 60)],
                )
                view = self.view(period=period)
                self.assertEqual(view["start"], start)
                self.assertEqual(len(view["chart"]), count)
                self.assertEqual(view["chart"][0], [2, 1])
                self.assertEqual(view["chart"][-1], [2, 1])
                self.assertIsNone(view["chart"][1])
                self.assertEqual(view["total"], 6)

    def test_week_comparison_detects_minute_gaps_per_server(self):
        a_week = 7 * 86400
        for sid in self.nodes:
            for t in (START - a_week, START):
                for minute in range(3):
                    if sid == "de" and t == START and minute == 1:
                        continue
                    self.db.execute(
                        "INSERT INTO samples VALUES(?,?,?,?,?)",
                        (sid, sid + ".0", t + minute * 60, 10, 5),
                    )
        data = history.comparison(self.db, self.nodes, "week", START + 120)
        self.assertEqual(data["current"]["down"], 30)
        self.assertEqual(data["previous"]["up"], 20)
        self.assertFalse(data["current"]["complete"])
        self.assertTrue(data["previous"]["complete"])
        self.assertFalse(history.comparison(self.db, self.nodes, "day", START)["current"]["measured"])
        scoped = history.comparison(self.db, {"nl": self.nodes["nl"]}, "week", START + 120)
        self.assertTrue(scoped["current"]["complete"])
        self.assertEqual(scoped["current"]["down"], 20)


if __name__ == "__main__":
    unittest.main()
