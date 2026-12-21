"""Small, on-demand metric snapshots from the Linux VPS."""

import os
import time
from pathlib import Path


def cpu_ticks(stat):
    values = [int(value) for value in stat.splitlines()[0].split()[1:9]]
    return sum(values), values[3] + values[4], values[7]


def memory_bytes(meminfo):
    fields = {}
    for line in meminfo.splitlines():
        key, value = line.split(":", 1)
        if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            fields[key] = int(value.split()[0]) * 1024
    return {
        "total": fields["MemTotal"],
        "available": fields["MemAvailable"],
        "swap_total": fields["SwapTotal"],
        "swap_free": fields["SwapFree"],
    }


def default_interface(routes):
    candidates = []
    for line in routes.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 8 and fields[1] == "00000000" and int(fields[3], 16) & 1:
            candidates.append((int(fields[6]), fields[0]))
    return min(candidates)[1] if candidates else None


def ipv6_interface(routes):
    candidates = []
    for line in routes.splitlines():
        fields = line.split()
        if len(fields) != 10 or fields[0] != "0" * 32 or fields[1] != "00":
            continue
        flags = int(fields[8], 16)
        if flags & 1 and not flags & 0x200 and fields[9] != "lo":
            candidates.append((int(fields[5], 16), fields[9]))
    return min(candidates)[1] if candidates else None


def read_optional(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def interface_bytes(devices, interface):
    for line in devices.splitlines()[2:]:
        name, _, data = line.partition(":")
        if name.strip() == interface:
            values = data.split()
            return {"name": interface, "received": int(values[0]), "sent": int(values[8])}
    return None


def read_linux():
    proc = Path("/proc")
    stat = (proc / "stat").read_text()
    files = os.statvfs("/")
    interface = default_interface(read_optional(proc / "net/route"))
    if not interface:
        interface = ipv6_interface(read_optional(proc / "net/ipv6_route"))
    return {
        "time": int(time.time()),
        "boot_id": read_optional(proc / "sys/kernel/random/boot_id"),
        "monotonic": time.monotonic(),
        "cpu": cpu_ticks(stat),
        "cores": sum(line.startswith("cpu") and line[3:4].isdigit() for line in stat.splitlines()),
        "load": os.getloadavg(),
        "uptime": int(float((proc / "uptime").read_text().split()[0])),
        "memory": memory_bytes((proc / "meminfo").read_text()),
        "disk": {
            "total": files.f_blocks * files.f_frsize,
            "free": files.f_bfree * files.f_frsize,
            "available": files.f_bavail * files.f_frsize,
        },
        "network": interface_bytes(read_optional(proc / "net/dev"), interface),
    }


def percent(part, whole):
    return round(100 * part / whole, 1) if whole > 0 else None


def metrics(current, previous):
    cpu_percent = None
    steal_percent = None
    rates = {"down": None, "up": None}
    if previous and current.get("boot_id") == previous.get("boot_id"):
        elapsed = current["monotonic"] - previous["monotonic"]
        ticks = current["cpu"][0] - previous["cpu"][0]
        idle = current["cpu"][1] - previous["cpu"][1]
        steal = current["cpu"][2] - previous["cpu"][2]
        if 0 < elapsed <= 45 and idle >= 0 and steal >= 0 and idle + steal <= ticks:
            cpu_percent = percent(ticks - idle - steal, ticks)
            steal_percent = percent(steal, ticks)
        net, old_net = current["network"], previous["network"]
        if 0 < elapsed <= 45 and net and old_net and net["name"] == old_net["name"]:
            for name, direction in (("down", "received"), ("up", "sent")):
                delta = net[direction] - old_net[direction]
                if delta >= 0:
                    rates[name] = round(delta / elapsed)

    memory = dict(current["memory"])
    memory["used"] = memory["total"] - memory["available"]
    memory["swap_used"] = memory["swap_total"] - memory["swap_free"]
    memory["percent"] = percent(memory["used"], memory["total"])
    disk = {key: value for key, value in current["disk"].items() if key != "free"}
    disk["used"] = disk["total"] - current["disk"]["free"]
    disk["percent"] = percent(disk["used"], disk["used"] + disk["available"])
    return {
        "time": current["time"],
        "uptime": current["uptime"],
        "cpu": {
            "percent": cpu_percent,
            "steal_percent": steal_percent,
            "cores": current["cores"],
            "load": current["load"],
        },
        "memory": memory,
        "disk": disk,
        "network": {**current["network"], **rates} if current["network"] else None,
    }
