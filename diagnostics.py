"""Bounded checks of existing VLESS routes, using an ephemeral local Xray client."""

import json
import os
import socket
import ssl
import subprocess
import time
from urllib.parse import parse_qs, urlsplit

XRAY = "/usr/local/bin/xray"
CONTROL_URL = "https://example.com/"


def client_config(url, query, port):
    transport = query.get("type", "tcp")
    security = query.get("security", "none")
    stream = {
        "network": {"tcp": "tcp", "raw": "raw", "ws": "ws", "xhttp": "xhttp"}[transport],
        "security": security,
    }
    if security == "reality":
        stream["realitySettings"] = {
            "serverName": query["sni"],
            "password": query["pbk"],
            "shortId": query.get("sid", ""),
            "fingerprint": query.get("fp") or "chrome",
            "spiderX": query.get("spx", ""),
        }
    elif security == "tls":
        stream["tlsSettings"] = {"serverName": query.get("sni", url.hostname)}
        if query.get("alpn"):
            stream["tlsSettings"]["alpn"] = query["alpn"].split(",")
    elif security != "none":
        raise ValueError("Unsupported security")
    if transport == "ws":
        stream["wsSettings"] = {"path": query.get("path", "/"), "host": query.get("host", url.hostname)}
    if transport == "xhttp":
        stream["xhttpSettings"] = {
            "path": query.get("path", "/"),
            "mode": query.get("mode", "auto"),
            "host": query.get("host", url.hostname),
        }
    client = {"id": url.username, "encryption": query.get("encryption", "none")}
    if query.get("flow"):
        client["flow"] = query["flow"]
    config = {
        "log": {"loglevel": "none", "access": "none", "error": "none"},
        "inbounds": [{"listen": "127.0.0.1", "port": port, "protocol": "socks"}],
        "outbounds": [
            {
                "protocol": "vless",
                "settings": {"vnext": [{"address": url.hostname, "port": url.port, "users": [client]}]},
                "streamSettings": stream,
            }
        ],
    }
    if query.get("fragment"):
        length, interval, packets = query["fragment"].split(",")
        stream["sockopt"] = {"dialerProxy": "fragment"}
        config["outbounds"].append(
            {
                "tag": "fragment",
                "protocol": "freedom",
                "settings": {"fragment": {"length": length, "interval": interval, "packets": packets}},
            }
        )
    return config


def wait_client(child, port):
    for _ in range(25):
        if child.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                return child.poll() is None
        except OSError:
            time.sleep(0.08)
    return False


def check(link, xray=XRAY):
    url = urlsplit(link.decode().strip())
    query = {key: values[0] for key, values in parse_qs(url.query, keep_blank_values=True).items()}
    report = []
    start = time.monotonic()

    def stage(key, status, reason=None, since=None):
        data = {"key": key, "status": status}
        if reason:
            data["reason"] = reason
        if since is not None:
            data["ms"] = round((time.monotonic() - since) * 1000)
        report.append(data)

    address = (url.hostname, url.port)
    try:
        # Xray itself has a separate bounded timeout for the end-to-end check.
        with socket.create_connection(address, timeout=3):
            stage("tcp", "ok", since=start)
    except OSError:
        stage("tcp", "failed", "unreachable", start)
        return report

    if query.get("security") == "tls" and not query.get("fragment"):
        tick = time.monotonic()
        try:
            context = ssl.create_default_context()
            if query.get("alpn"):
                context.set_alpn_protocols(query["alpn"].split(","))
            with socket.create_connection(address, timeout=3) as raw:
                with context.wrap_socket(raw, server_hostname=query.get("sni", url.hostname)):
                    stage("tls", "ok", since=tick)
        except ssl.SSLCertVerificationError:
            stage("tls", "failed", "certificate", tick)
            return report
        except OSError:
            stage("tls", "failed", "handshake", tick)
            return report
    elif query.get("security") == "reality":
        stage("tls", "skipped", "reality")

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    tick = time.monotonic()
    try:
        config = json.dumps(client_config(url, query, port)).encode()
        with subprocess.Popen(
            [xray, "run", "-c", "stdin:"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as child:
            try:
                child.stdin.write(config)
                child.stdin.close()
                if not wait_client(child, port):
                    stage("client", "failed", "client", tick)
                    return report
                stage("client", "ok", since=tick)
                tick = time.monotonic()
                result = subprocess.run(
                    [
                        "/usr/bin/curl",
                        "--disable",
                        "--noproxy",
                        "",
                        "--socks5-hostname",
                        f"127.0.0.1:{port}",
                        "--silent",
                        "--max-time",
                        "8",
                        "--output",
                        os.devnull,
                        "--write-out",
                        "%{http_code}",
                        CONTROL_URL,
                    ],
                    capture_output=True,
                    check=False,
                    timeout=9,
                    text=True,
                )
                if (
                    result.returncode == 0
                    and result.stdout.isdecimal()
                    and 200 <= int(result.stdout) < 400
                ):
                    stage("request", "ok", since=tick)
                else:
                    stage("request", "failed", "timeout" if result.returncode == 28 else "proxy", tick)
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        child.kill()
                child.wait()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        key = "request" if report[-1]["key"] == "client" else "client"
        stage(key, "failed", "client" if key == "client" else "proxy", tick)
    return report
