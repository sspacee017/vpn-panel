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
from collections import Counter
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


def process_paths(proc):
    """Recognize the direct Xray CLI, never guess which config a wrapper loaded."""
    argv = [os.fsdecode(arg) for arg in (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")]
    if not argv or not argv[0]:
        raise ValueError()
    binary = Path(argv[0])
    if not binary.is_absolute():
        binary = proc / "exe"
    if len(argv) < 2 or (argv[1] != "run" and not argv[1].startswith("-")):
        raise ValueError()
    paths = []
    args = iter(argv[1:])
    for arg in args:
        option, equals, value = arg.partition("=")
        if option in ("-confdir", "--confdir"):
            raise ValueError()
        if option in ("-c", "-config", "--c", "--config"):
            name = value if equals else next(args, "")
            if not name or name.startswith("-"):
                raise ValueError()
            paths.append(Path(name))
    (config,) = paths
    if not config.is_absolute():
        config = proc / "cwd" / config
    return binary, config


def verify_service(server):
    """Match the selected systemd process and config before trusting or restarting it."""
    props = (
        run(
            "systemctl",
            "show",
            server["unit"],
            "-p",
            "MainPID",
            "-p",
            "ActiveState",
            "-p",
            "InvocationID",
            timeout=3,
        )
        .decode()
        .splitlines()
    )
    info = dict(prop.split("=", 1) for prop in props if "=" in prop)
    pid = int(info["MainPID"])
    if info["ActiveState"] != "active" or pid <= 1:
        raise ValueError()
    proc = Path("/proc") / str(pid)
    binary, config = process_paths(proc)
    # A hard link shares the inode until the panel atomically replaces just one name.
    if not binary.samefile(server["binary"]) or config.resolve(strict=True) != Path(
        server["config"]
    ).resolve(strict=True):
        raise ValueError()
    if not info.get("InvocationID"):
        # Older systemd versions may not export InvocationID. Start time is in ticks since boot.
        start_ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        return f"{pid}:{start_ticks}"
    return info["InvocationID"]


def api_endpoint(cfg):
    """Resolve the direct StatsService listener or a legacy routed local inbound."""
    api = cfg.get("api", {})
    if "StatsService" not in api.get("services", []) or "stats" not in cfg:
        raise ValueError()
    if api.get("listen"):
        host, port = api["listen"].rsplit(":", 1)
        host = host.strip("[]")
    else:
        api_tag = api["tag"]
        tags = {
            tag
            for rule in cfg["routing"]["rules"]
            if rule.get("outboundTag") == api_tag
            for tag in rule.get("inboundTag", [])
            if tag
        }
        (inbound,) = (
            i for i in cfg["inbounds"] if i.get("tag") in tags and i["protocol"] == "dokodemo-door"
        )
        host, port = inbound["listen"], inbound["port"]
    if host == "localhost":
        host = "127.0.0.1"
    ip = ipaddress.ip_address(host)
    if not ip.is_loopback or not 1 <= int(port) <= 65535:
        raise ValueError()
    return f"[{ip}]:{int(port)}" if ip.version == 6 else f"{ip}:{int(port)}"


def counters(cfg, binary):
    try:
        addr = api_endpoint(cfg)
        result = json.loads(run(binary, "api", "statsquery", "-s", addr))
        # StatsService omits the repeated field entirely until there's traffic.
        if result == {}:
            return {}
        values = {r["name"]: int(r.get("value", 0)) for r in result["stat"]}
        if any(value < 0 for value in values.values()) or len(values) != len(result["stat"]):
            return None
        return values
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        return None


def fingerprint(row):
    return hashlib.sha256(row["id"].lower().encode()).hexdigest()


# Xray reads only "clients". Keep the complete paused entries in the same
# atomically replaced file, protected by exactly the same owner and permissions.
PAUSED = "spacePausedClients"


def change_access(server, path, original, cfg, inbound, generation, changes):
    settings = inbound["settings"]
    clients, paused = settings["clients"], settings.get(PAUSED, [])
    all_clients = clients + paused
    keys = {fingerprint(client) for client in all_clients}
    if not changes or len(keys) != len(all_clients) or not set(changes) <= keys:
        return {"error": "not_active"}
    if not all(type(v) is bool for v in changes.values()):
        raise ValueError()
    parked = {fingerprint(c) for c in paused}
    target = {key for key in keys if changes.get(key, key in parked)}
    if target == parked:
        return {}
    settings["clients"] = [c for c in all_clients if fingerprint(c) not in target]
    if target:
        settings[PAUSED] = [c for c in all_clients if fingerprint(c) in target]
    else:
        settings.pop(PAUSED, None)
    return activate(server, path, original, cfg, inbound, generation)


def snapshot(server, cfg, inbound, clients):
    generation = verify_service(server)
    totals = counters(cfg, server["binary"])
    levels = cfg.get("policy", {}).get("levels", {})
    profiles = []
    emails = Counter(
        c.get("email") for i in cfg["inbounds"] for c in (i.get("settings") or {}).get("clients", [])
    )
    for i, client in enumerate(clients, 1):
        email = client.get("email")
        level = levels.get(str(client.get("level", 0)), {})
        enabled = (
            email
            and emails[email] == 1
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
    for i, client in enumerate(inbound["settings"].get(PAUSED, []), len(clients) + 1):
        profiles.append(
            dict(key=fingerprint(client), name=client.get("email") or f"Профиль {i}", state="paused")
        )
    if len({r["key"] for r in profiles}) != len(profiles):
        raise ValueError()
    stream = inbound.get("streamSettings", {})
    transport = " · ".join(
        [stream.get("security", "VLESS").upper(), stream.get("network", "tcp").upper()]
    )
    if verify_service(server) != generation:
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
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            with socket.create_connection((host, int(inbound["port"])), timeout=0.3):
                verify_service(server)
                return
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
    raise TimeoutError()


def activate(server, path, original, cfg, inbound, generation):
    updated = (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode()
    try:
        run(server["binary"], "run", "-test", "-config", "stdin:", data=updated, timeout=15)
    except subprocess.SubprocessError:
        return {"error": "validation"}
    if verify_service(server) != generation or path.is_symlink() or path.read_bytes() != original:
        return {"error": "config"}
    attrs = path.stat()
    install(path, updated, attrs)
    try:
        restart(server, inbound)
    except Exception:
        try:
            if path.is_symlink() or path.read_bytes() != updated:
                return {"error": "recovery"}
            install(path, original, attrs)
            restart(server, inbound)
        except Exception:
            return {"error": "recovery"}
        return {"error": "rolled_back"}
    return {}


def execute(server, op, args):
    path = Path(server["config"])
    # Atomic replacement changes the inode. Lock the directory through validation,
    # restart and rollback so another SSH session cannot edit the replacement.
    if op in ("add", "delete", "access"):
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"error": "busy"}
            return apply_request(server, op, args, path)
        finally:
            os.close(fd)
    return apply_request(server, op, args, path)


def apply_request(server, op, args, path):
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
        clients = inbound["settings"].setdefault("clients", [])
        if op == "snapshot":
            result = snapshot(server, cfg, inbound, clients)
            if args.get("subscription_keys"):
                requested = set(args["subscription_keys"])
                result["credentials"] = {
                    fingerprint(c): c["id"] for c in clients if fingerprint(c) in requested
                }
            return result
        generation = verify_service(server)
        parked = inbound["settings"].get(PAUSED, [])
        if op == "access":
            if inbound["settings"].get("users"):
                return {"error": "config"}
            return change_access(server, path, original, cfg, inbound, generation, args["changes"])
        if op == "add":
            if any(c.get("email") == args["email"] for c in parked):
                return {"error": "blocked"}
            matches = [c for c in clients if c.get("email") == args["email"]]
            if matches:
                (client,) = matches
                if client.get("flow", "") != args["flow"]:
                    return {"error": "template"}
            else:
                client = {"email": args["email"], "id": str(uuid.uuid4())}
                if args["flow"]:
                    client["flow"] = args["flow"]
                clients.append(client)
                result = activate(server, path, original, cfg, inbound, generation)
                if result:
                    return result
        else:
            matches = [c for c in clients + parked if fingerprint(c) == args["key"]]
            if len(matches) != 1:
                return {"error": "not_active"}
            client = matches[0]
            if op == "delete":
                if client in parked:
                    parked.remove(client)
                    if not parked:
                        inbound["settings"].pop(PAUSED)
                else:
                    clients.remove(client)
                return activate(server, path, original, cfg, inbound, generation)
            if client in parked:
                return {"error": "blocked"}
        if op not in ("link", "add"):
            raise ValueError()
        return dict(credential=str(uuid.UUID(client["id"])), key=fingerprint(client))


def main(server, op, args):
    try:
        if op == "diagnostic":
            verify_service(server)
            result = {"stages": check(args["link"].encode(), server["binary"])}
        else:
            result = execute(server, op, args)
    except Exception:
        # Keep host metrics available if the service or config is unavailable.
        result = {"raw": read_linux(), "xray_error": True} if op == "snapshot" else {"error": "config"}
    print(json.dumps(result))
