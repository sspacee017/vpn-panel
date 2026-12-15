"""One request per SSH session. No resident agent or credential cache on the VPS."""

import fcntl
import hashlib
import ipaddress
import json
import os
import socket
import stat
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

# SSH runs this module after the selected helper in the same interpreter.
if __name__ != "__main__":
    from diagnostics import check
    from server_metrics import read_linux


def run(*args, timeout=6, data=None):
    return subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=True).stdout


def install(path, data, original_stat):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".panel-", delete=False) as file:
        temporary = Path(file.name)
        try:
            os.fchmod(file.fileno(), stat.S_IMODE(original_stat.st_mode))
            os.fchown(file.fileno(), original_stat.st_uid, original_stat.st_gid)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def counters(cfg, binary):
    api = cfg.get("api", {})
    try:
        addr = api["listen"]
        host, port = addr.rsplit(":", 1)
        if not ipaddress.ip_address(host.strip("[]")).is_loopback or not 1 <= int(port) <= 65535:
            return None
        if "StatsService" not in api["services"] or "stats" not in cfg:
            return None
        result = json.loads(run(binary, "api", "statsquery", "-s", addr))
        return {r["name"]: int(r.get("value", 0)) for r in result.get("stat", [])}
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        return None


def fingerprint(row):
    return hashlib.sha256(row["id"].lower().encode()).hexdigest()


def snapshot(server, cfg, inbound, clients):
    unit = server["unit"]
    generation = run("systemctl", "show", unit, "-p", "InvocationID", "--value").decode().strip()
    run("systemctl", "is-active", "--quiet", unit)
    totals = counters(cfg, server["binary"])
    levels = cfg.get("policy", {}).get("levels", {})
    profiles = []
    emails = [c.get("email") for i in cfg["inbounds"] for c in i.get("settings", {}).get("clients", [])]
    for i, client in enumerate(clients, 1):
        email = client.get("email")
        level = levels.get(str(client.get("level", 0)), {})
        enabled = (
            email
            and emails.count(email) == 1
            and level.get("statsUserUplink")
            and level.get("statsUserDownlink")
        )
        row = dict(key=fingerprint(client), name=email or f"Профиль {i}", state="disabled")
        if enabled and totals is not None:
            prefix = "user>>>" + email + ">>>traffic>>>"
            row.update(
                state="ok", down=totals.get(prefix + "downlink", 0), up=totals.get(prefix + "uplink", 0)
            )
        elif enabled:
            row.update(state="unavailable")
        profiles.append(row)
    if len({r["key"] for r in profiles}) != len(profiles):
        raise ValueError()
    stream = inbound.get("streamSettings", {})
    transport = " · ".join(
        [stream.get("security", "VLESS").upper(), stream.get("network", "tcp").upper()]
    )
    if run("systemctl", "show", unit, "-p", "InvocationID", "--value").decode().strip() != generation:
        raise ValueError()
    return dict(
        profiles=profiles,
        generation=generation,
        stats=totals is not None,
        transport=transport,
        raw=read_linux(),
    )


def restart(server, inbound):
    run("systemctl", "restart", server["unit"], timeout=35)
    host = inbound.get("listen") or "127.0.0.1"
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    for _ in range(25):
        time.sleep(0.2)
        try:
            with socket.create_connection((host, int(inbound["port"])), timeout=0.3):
                run("systemctl", "is-active", "--quiet", server["unit"])
                return
        except (OSError, subprocess.SubprocessError):
            pass
    raise TimeoutError()


def activate(server, path, original, cfg, inbound):
    updated = (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode()
    try:
        run(server["binary"], "run", "-test", "-config", "stdin:", data=updated, timeout=15)
    except subprocess.SubprocessError:
        return {"error": "validation"}
    if path.read_bytes() != original:
        return {"error": "config"}
    attrs = path.stat()
    install(path, updated, attrs)
    try:
        restart(server, inbound)
    except Exception:
        try:
            if path.read_bytes() != updated:
                return {"error": "recovery"}
            install(path, original, attrs)
            restart(server, inbound)
        except Exception:
            return {"error": "recovery"}
        return {"error": "rolled_back"}
    return {}


def execute(server, op, args):
    path = Path(server["config"])
    if path.is_symlink() or not path.is_file():
        raise ValueError()
    with path.open("rb") as source:
        fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = source.read()
        cfg = json.loads(original)
        (inbound,) = (
            i
            for i in cfg["inbounds"]
            if i["protocol"] == "vless" and (not server["tag"] or i.get("tag") == server["tag"])
        )
        clients = inbound["settings"]["clients"]
        if op == "snapshot":
            return snapshot(server, cfg, inbound, clients)
        if op == "add":
            matches = [c for c in clients if c.get("email") == args["email"]]
            if matches:
                (client,) = matches
            else:
                client = {"email": args["email"], "id": str(uuid.uuid4())}
                if args["flow"]:
                    client["flow"] = args["flow"]
                clients.append(client)
                result = activate(server, path, original, cfg, inbound)
                if result:
                    return result
        else:
            matches = [c for c in clients if fingerprint(c) == args["key"]]
            if len(matches) != 1:
                return {"error": "not_active"}
            client = matches[0]
            if op == "delete":
                clients.remove(client)
                return activate(server, path, original, cfg, inbound)
        if op not in ("link", "add"):
            raise ValueError()
        return dict(credential=str(uuid.UUID(client["id"])), key=fingerprint(client))


def main(server, op, args):
    try:
        if op == "diagnostic":
            result = {"stages": check(args["link"].encode(), server["binary"])}
        else:
            result = execute(server, op, args)
    except Exception:
        # Keep host metrics available if the service or config is unavailable.
        result = {"raw": read_linux(), "xray_error": True} if op == "snapshot" else {"error": "config"}
    print(json.dumps(result))
