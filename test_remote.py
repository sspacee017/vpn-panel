"""Offline checks for SSH requests, systemd binding and telemetry."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import connections
import diagnostics
import remote
import server_metrics


def settings(**overrides):
    data = dict(
        name="Test",
        host="host.example.org",
        port=22,
        user="admin",
        unit="xray.service",
        config="/etc/xray/config.json",
        binary="/usr/local/bin/xray",
        routes="Home | vless://{id}@host.example.org:443?security=tls",
    )
    return connections.settings({**data, **overrides})


class ConnectTest(unittest.TestCase):
    def test_validate_normalize_endpoints(self):
        self.assertEqual(settings(host="[2001:0db8::1]")["host"], "2001:db8::1")
        self.assertEqual(settings(host="My.Example.Org.")["host"], "my.example.org")
        for host in (":::", "a..b", "999.1.1.1", "example.org:900", "host/other", "host;echo"):
            with self.subTest(host=host), self.assertRaises(connections.Problem):
                settings(host=host)

    def test_invalid_or_duplicate_templates(self):
        for template in (
            "broken",
            "Home | vless://{id}@host:44444?flow=a&flow=b",
            "Work | vless://{id}@host:65536",
            "Work | vless://{id}@host:443#profile",
            "Home | vless://{id}@host:444",
            "Work | vless://{id}@host.example.org:443?security=tls",
        ):
            with self.subTest(template=template), self.assertRaises(connections.Problem):
                settings(routes=settings()["routes"] + "\n" + template)

    def test_missing_explicit_key_does_not_fall_back_to_agent(self):
        with tempfile.TemporaryDirectory() as folder, patch("connections.subprocess.run") as run:
            with self.assertRaisesRegex(connections.Problem, "ssh"):
                connections.request(settings(identity=folder + "/missing"), "snapshot")
            run.assert_not_called()

    def test_program_can_execute_in_standalone_python(self):
        # Pass the generated stdin payload to a child interpreter, without running SSH, Xray or systemd.
        runner = subprocess.run
        with tempfile.TemporaryDirectory() as folder, patch("connections.subprocess.run") as ssh:
            ssh.return_value.stdout = b"{}"
            connections.request(settings(config=folder + "/missing.json"), "link", key="profile")
            argv = ssh.call_args.args[0]
            self.assertEqual(argv[-3:], ["--", "host.example.org", "python3 -"])
            self.assertIn("-oStrictHostKeyChecking=yes", argv)
            self.assertIn("-oForwardAgent=no", argv)
            self.assertNotIn("profile", str(argv))
            result = runner(
                ["python3", "-I", "-"],
                input=ssh.call_args.kwargs["input"],
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(result.stdout), {"error": "config"})


class BindingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.server = settings(config=str(self.root / "x.json"), binary=str(self.root / "xray"))
        self.config = Path(self.server["config"])
        self.binary = Path(self.server["binary"])
        self.binary.touch()
        self.config.write_text(
            '{"inbounds":[{"protocol":"vless","port":443,"settings":{"clients":[]}}]}'
        )
        self.original = self.config.read_bytes()
        self.props = b"InvocationID=test-invocation\nMainPID=3210\nActiveState=active\n"

    def test_recognize_explicit_config_flags_only(self):
        cmdline = self.root / "cmdline"
        for flag in ("-c", "-config", "--config", "--c"):
            for separator in ("=", "\0"):
                cmdline.write_bytes(f"{self.binary}\0run\0{flag}{separator}{self.config}\0".encode())
                self.assertEqual(remote.process_paths(self.root), (self.binary, self.config))
        for args in ("-c\0", "-confdir=/conf", "-c\0file\0-config=/other", "-c\0file\0--confdir\0/etc"):
            cmdline.write_bytes(f"{self.binary}\0run\0{args}\0".encode())
            with self.subTest(args=args), self.assertRaises(ValueError):
                remote.process_paths(self.root)

    def test_binding_different_service_blocks_replace(self):
        for wrong in ((self.config, self.config), (self.binary, self.binary)):
            with (
                patch("remote.run", return_value=self.props) as run,
                patch("remote.process_paths", return_value=wrong),
                patch("remote.install") as install,
            ):
                with self.assertRaises(ValueError):
                    remote.execute(self.server, "add", dict(email="test", flow=""))
                install.assert_not_called()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(self.config.read_bytes(), self.original)

    def test_service_restart_before_install_aborts_edit(self):
        with (
            patch("remote.run"),
            patch("remote.verify_service", side_effect=["old", "new"]),
            patch("remote.install") as install,
        ):
            result = remote.execute(self.server, "add", dict(email="test", flow=""))
            self.assertEqual(result, {"error": "config"})
            install.assert_not_called()

    def test_directory_lock_covers_replacement(self):
        def during_restart(*_):
            result = remote.execute(self.server, "add", dict(email="concurrent", flow=""))
            self.assertEqual(result, {"error": "busy"})

        with (
            patch("remote.run", return_value=self.props),
            patch("remote.process_paths", return_value=(self.binary, self.config)),
            patch("remote.restart", side_effect=during_restart),
        ):
            result = remote.execute(self.server, "add", dict(email="test", flow=""))
            self.assertIn("credential", result)
            clients = json.loads(self.config.read_bytes())["inbounds"][0]["settings"]["clients"]
            self.assertEqual([c["email"] for c in clients], ["test"])

    def test_config_error_still_returns_host_metrics(self):
        output = io.StringIO()
        with (
            patch("remote.verify_service", side_effect=ValueError),
            patch("remote.read_linux", return_value={"time": 42}),
            contextlib.redirect_stdout(output),
        ):
            remote.main(self.server, "snapshot", {})
        self.assertEqual(json.loads(output.getvalue()), {"raw": {"time": 42}, "xray_error": True})


class CountersTest(unittest.TestCase):
    def setUp(self):
        self.inbound = {
            "protocol": "vless",
            "settings": {"clients": [{"email": "a", "id": str(uuid.uuid4())}]},
        }
        self.cfg = {
            "inbounds": [self.inbound],
            "stats": {},
            "api": {"tag": "api", "services": ["StatsService"], "listen": "127.0.0.1:10085"},
            "policy": {"levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True}}},
        }

    def snapshot(self, reply):
        with (
            patch("remote.verify_service", return_value="test"),
            patch("remote.read_linux", return_value={}),
            patch("remote.run", return_value=json.dumps(reply).encode()),
        ):
            return remote.snapshot(
                settings(), self.cfg, self.inbound, self.inbound["settings"]["clients"]
            )["profiles"][0]

    def test_empty_and_partial_stats(self):
        for reply, expected in [
            ({}, (0, 0)),
            ({"stat": [{"name": "user>>>a>>>traffic>>>uplink", "value": "500"}]}, (500, 0)),
        ]:
            profile = self.snapshot(reply)
            self.assertEqual(profile["state"], "ok")
            self.assertEqual((profile["up"], profile["down"]), expected)
            self.assertNotIn(self.inbound["settings"]["clients"][0]["id"], json.dumps(profile))

    def test_broken_reply_is_not_zero(self):
        for reply in [{"error": "failed"}, {"stat": [{"name": "bad", "value": -1}]}, {"stat": None}]:
            self.assertEqual(self.snapshot(reply)["state"], "unavailable")

    def test_duplicate_email_does_not_double_count(self):
        self.cfg["inbounds"].append(self.inbound)
        self.assertEqual(self.snapshot({})["state"], "disabled")

    def test_local_api_routing(self):
        self.assertEqual(remote.api_endpoint(self.cfg), "127.0.0.1:10085")
        self.cfg["api"]["listen"] = "[::1]:1010"
        self.assertEqual(remote.api_endpoint(self.cfg), "[::1]:1010")
        del self.cfg["api"]["listen"]
        self.cfg["inbounds"].append(
            {"tag": "local", "protocol": "dokodemo-door", "listen": "127.0.0.1", "port": 1155}
        )
        self.cfg["routing"] = {"rules": [{"inboundTag": ["local"], "outboundTag": "api"}]}
        self.assertEqual(remote.api_endpoint(self.cfg), "127.0.0.1:1155")
        self.cfg["inbounds"][-1]["listen"] = "0.0.0.0"
        with patch("remote.run") as run:
            self.assertIsNone(remote.counters(self.cfg, "xray"))
            run.assert_not_called()


class LinuxMetricsTest(unittest.TestCase):
    def test_ipv6_default(self):
        route = (
            "0" * 32
            + " 00 "
            + "0" * 32
            + " 00 "
            + "0" * 32
            + " 00000001 00000000 00000000 00000003 eth0"
        )
        self.assertEqual(server_metrics.ipv6_interface(route), "eth0")
        self.assertIsNone(server_metrics.ipv6_interface(""))

    def test_no_stale_rate_after_gap_or_reboot(self):
        sample = dict(
            boot_id="b",
            time=100,
            monotonic=100,
            uptime=90,
            cores=2,
            cpu=[40, 20, 1],
            load=[0, 0, 0],
            memory=dict(total=10, available=6, swap_total=0, swap_free=0),
            disk=dict(total=100, available=44, free=54),
            network=dict(name="eth0", received=400, sent=120),
        )
        old = dict(
            sample, monotonic=90, cpu=[20, 10, 1], network=dict(name="eth0", received=100, sent=20)
        )
        self.assertEqual(server_metrics.metrics(sample, old)["network"]["down"], 30)
        for previous in [dict(old, boot_id="a"), dict(old, monotonic=40)]:
            data = server_metrics.metrics(sample, previous)
            self.assertIsNone(data["network"]["down"])
            self.assertIsNone(data["cpu"]["percent"])

    def test_xhttp_host(self):
        cfg = diagnostics.client_config(
            urlsplit("vless://test@host:443"), dict(type="xhttp", host="origin"), 4430
        )
        self.assertEqual(cfg["outbounds"][0]["streamSettings"]["xhttpSettings"]["host"], "origin")
