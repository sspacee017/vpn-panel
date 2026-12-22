"""Profile policies and the server-side VLESS client lifecycle, entirely offline."""

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import access
import history
import panel
import remote
from connections import Problem
from test_panel import reading, server


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.p = panel.Panel(":memory:")
        self.addCleanup(self.p.db.close)
        self.p.db.executescript(access.SCHEMA)
        self.a, self.b = [self.p.configure(server(name))["id"] for name in ("de", "fi")]
        self.key = self.a + ".same"
        self.now = 1738368000 - 30  # 30s before Feb 1, UTC
        for sid in (self.a, self.b):
            history.record(self.p.db, sid, reading(100, 200), self.now - 10)
            history.record(self.p.db, sid, reading(150, 200), self.now)
        mock = patch.object(self.p, "remote", return_value={})
        self.remote = mock.start()
        self.addCleanup(mock.stop)

    def write(self, op="update", **kwargs):
        body = dict(operation=op, ids=[self.key], confirmed=True)
        return access.write(self.p, {**body, **kwargs}, self.now)

    def policy(self, key=None):
        data = [dict(id=key or self.key)]
        access.annotate(self.p.db, data, self.now)
        return data[0]["access"]

    def test_bulk_group_needs_no_restart_and_can_be_cleared(self):
        ids = [self.key, self.b + ".same"]
        self.assertEqual(self.write(group="Work", confirmed=False, ids=ids), dict(updated=2, errors=[]))
        self.assertTrue(all(self.policy(k)["group"] == "Work" for k in ids))
        self.write(group="", confirmed=False)
        self.assertEqual(self.policy()["group"], "")
        self.assertEqual(self.policy(ids[1])["group"], "Work")
        self.remote.assert_not_called()

    def test_meter_counts_new_bytes_during_quota_lifetime(self):
        self.write(quota=100)
        self.assertEqual(self.policy()["used"], 0)
        history.record(self.p.db, self.a, reading(170, 225), self.now + 1)
        self.assertEqual(self.policy()["used"], 45)
        self.write(quota=200)
        self.assertEqual(self.policy()["used"], 45)
        self.write("reset")
        history.record(self.p.db, self.a, reading(180, 240), self.now + 2)
        self.p.db.execute("DELETE FROM samples")
        self.assertEqual(self.policy()["used"], 25)
        self.write(quota=None)
        self.assertEqual(self.policy()["used"], 0)
        self.remote.assert_not_called()

    def test_quota_pauses_on_threshold_and_monthly_resume(self):
        self.write(quota=100, monthly=True)
        history.record(self.p.db, self.a, reading(190, 260), self.now + 1)
        self.assertTrue(access.denied(self.p.db, self.key, self.now))
        access.enforce(self.p, self.a, self.now + 1)
        self.assertEqual(self.policy()["reason"], "quota")
        self.assertTrue(self.policy()["paused"])
        access.enforce(self.p, self.a, self.now + 2)
        self.assertEqual(self.remote.call_count, 1)
        self.now += 30
        access.enforce(self.p, self.a, self.now)
        self.assertEqual(self.policy()["used"], 0)
        self.assertFalse(access.denied(self.p.db, self.key, self.now))
        self.assertEqual(
            [x.kwargs["changes"] for x in self.remote.call_args_list], [{"same": True}, {"same": False}]
        )

    def test_monthly_reset_includes_first_sample(self):
        self.write(quota=200, monthly=True)
        history.record(self.p.db, self.a, reading(200, 225), self.now + 10)
        self.now += 30
        history.record(self.p.db, self.a, reading(205, 240), self.now)
        access.enforce(self.p, self.a, self.now)
        self.assertEqual(self.policy()["used"], 20)
        self.remote.assert_not_called()

    def test_manual_block_survives_extension(self):
        self.write(expires=self.now + 5)
        self.remote.assert_not_called()
        self.now += 5
        access.enforce(self.p, self.a, self.now)
        self.assertEqual(self.policy()["reason"], "expired")
        self.write("block")
        self.write("extend", days=5)
        self.assertEqual(self.policy()["expires"], self.now + 5 * 86400)
        self.assertEqual(self.policy()["reason"], "blocked")
        self.assertEqual(self.remote.call_count, 1)
        self.write("unblock")
        self.assertFalse(self.policy()["paused"])
        self.assertEqual(self.remote.call_count, 2)

    def test_bulk_is_one_request_per_server(self):
        pair = reading(100, 200)
        pair["profiles"].append(dict(pair["profiles"][0], key="two"))
        history.record(self.p.db, self.a, pair, self.now + 1)
        self.write("block", ids=[self.key, self.a + ".two", self.b + ".same"])
        self.assertEqual(self.remote.call_count, 2)
        self.assertEqual(self.remote.call_args_list[0].kwargs["changes"], {"same": True, "two": True})
        self.assertEqual(self.remote.call_args_list[1].kwargs["changes"], {"same": True})

    def test_invalid_batch_rolls_back_before_any_ssh(self):
        for body in [
            dict(ids=[self.key, self.b + ".missing"]),
            dict(ids=[self.key, self.key]),
            dict(confirmed=False),
        ]:
            with self.assertRaises(Problem):
                self.write("block", **body)
        self.assertFalse(self.policy()["blocked"])
        self.remote.assert_not_called()

    def test_invalid_fields_and_missing_stats(self):
        for body in [
            dict(quota=-1),
            dict(monthly=1),
            dict(quota=1.5),
            dict(expires=True),
            dict(group="a" * 65),
        ]:
            with self.assertRaisesRegex(Problem, "invalid"):
                self.write(**body)
        self.p.db.execute("UPDATE profiles SET state='disabled'")
        with self.assertRaisesRegex(Problem, "stats"):
            self.write(quota=500)

    def test_paused_import_never_reactivates_unrequested(self):
        data = reading(0, 0)
        data["profiles"][0].update(state="paused", key="imported")
        history.record(self.p.db, self.a, data, self.now + 1)
        entry = self.policy(self.a + ".imported")
        self.assertTrue(entry["blocked"])
        self.assertTrue(entry["paused"])
        access.enforce(self.p, self.a, self.now + 2)
        self.remote.assert_not_called()

    def test_ssh_loss_observed_success_no_duplicate_request(self):
        self.remote.side_effect = Problem("ssh")
        self.assertEqual(self.write("block")["errors"], [dict(sid=self.a, error="ssh")])
        self.assertTrue(access.denied(self.p.db, self.key, self.now))
        self.assertFalse(self.policy()["paused"])
        access.enforce(self.p, self.a, self.now + 1)
        data = reading(0, 0)
        data["profiles"][0]["state"] = "paused"
        history.record(self.p.db, self.a, data, self.now + 2)
        access.enforce(self.p, self.a, self.now + 2)
        self.assertTrue(self.policy()["paused"])
        self.assertIsNone(self.policy()["error"])
        self.assertEqual(self.remote.call_count, 1)

    def test_lost_block_then_unblock_keeps_links_hidden_until_confirmed(self):
        self.remote.side_effect = Problem("ssh")
        self.write("block")
        self.write("unblock")
        self.assertTrue(access.denied(self.p.db, self.key, self.now))
        self.assertEqual(self.remote.call_args.kwargs["changes"], {"same": False})
        self.remote.side_effect = None
        access.enforce(self.p, self.a, self.now + 60)
        self.assertFalse(access.denied(self.p.db, self.key, self.now + 60))

    def test_hard_failure_waits_for_explicit_retry(self):
        self.remote.side_effect = Problem("rolled_back")
        self.write("block")
        access.enforce(self.p, self.a, self.now + 1000)
        self.assertEqual(self.remote.call_count, 1)
        self.remote.side_effect = None
        self.write("retry")
        self.assertTrue(self.policy()["paused"])
        self.assertIsNone(self.policy()["error"])


class RemoteAccessTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "xray.json"
        self.server = dict(server("nl"), config=str(self.path), tag="selected")
        self.clients = [
            dict(id=str(uuid.uuid4()), email=name, level=1, flow="xtls-rprx-vision")
            for name in ("A", "B")
        ]
        self.keys = [remote.fingerprint(c) for c in self.clients]
        inbound = dict(protocol="vless", tag="selected", settings=dict(clients=self.clients))
        self.other = dict(protocol="vless", tag="other", settings=dict(clients=[self.clients[0]]))
        self.path.write_text(json.dumps(dict(inbounds=[inbound, self.other])))
        for field, val in [
            ("restart", None),
            ("run", b"{}"),
            ("verify_service", "generation"),
            ("read_linux", {}),
        ]:
            p = patch.object(remote, field, return_value=val)
            setattr(self, field, p.start())
            self.addCleanup(p.stop)

    def execute(self, op="access", **args):
        return remote.execute(self.server, op, args)

    def test_pause_resume_idempotent_and_preserves_every_credential(self):
        changes = dict.fromkeys(self.keys, True)
        self.assertEqual(self.execute(changes=changes), {})
        self.assertEqual(self.execute(changes=changes), {})
        self.assertEqual(self.restart.call_count, 1)
        cfg = json.loads(self.path.read_bytes())
        self.assertEqual(cfg["inbounds"][1], self.other)
        self.assertEqual(cfg["inbounds"][0]["settings"]["clients"], [])
        self.assertEqual(cfg["inbounds"][0]["settings"][remote.PAUSED], self.clients)
        self.assertEqual(self.execute("link", key=self.keys[0]), {"error": "blocked"})
        self.assertEqual(self.execute("add", email="A", flow=""), {"error": "blocked"})
        self.assertEqual(self.execute(changes=dict.fromkeys(self.keys, False)), {})
        resumed = json.loads(self.path.read_bytes())["inbounds"][0]["settings"]
        self.assertEqual(resumed, dict(clients=self.clients))
        self.assertEqual(self.restart.call_count, 2)

    def test_requested_credentials_are_active_and_opt_in_only(self):
        self.assertNotIn("credentials", self.execute("snapshot"))
        subset = self.execute("snapshot", subscription_keys=self.keys[:1])
        self.assertEqual(subset["credentials"], {self.keys[0]: self.clients[0]["id"]})
        self.execute(changes={self.keys[0]: True})
        snap = self.execute("snapshot", subscription_keys=self.keys)
        self.assertEqual(snap["credentials"], {self.keys[1]: self.clients[1]["id"]})
        self.assertNotIn(self.clients[0]["id"], json.dumps(snap))
        self.assertEqual(snap["profiles"][-1]["state"], "paused")
        self.assertEqual(self.execute("delete", key=self.keys[0]), {})
        self.assertEqual(len(self.execute("snapshot")["profiles"]), 1)

    def test_bad_key_is_atomic_and_failed_restart_rolls_back(self):
        original = self.path.read_bytes()
        self.assertEqual(
            self.execute(changes={self.keys[0]: True, "bad": True}), dict(error="not_active")
        )
        self.restart.assert_not_called()
        self.restart.side_effect = [TimeoutError(), None]
        self.assertEqual(self.execute(changes=dict.fromkeys(self.keys, True)), dict(error="rolled_back"))
        self.assertEqual(self.path.read_bytes(), original)
