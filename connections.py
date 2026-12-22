"""Validate administrator settings and send a fixed Python program over SSH."""

import hashlib
import ipaddress
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent


class Problem(Exception):
    pass


def hostname(value):
    """Normalize DNS/IPv4/IPv6 literals before deduplication and SSH invocation."""
    if ":" in value:
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1]
        if "%" in value:
            raise ValueError()
        return str(ipaddress.IPv6Address(value))
    if re.fullmatch(r"[0-9.]+", value):
        return str(ipaddress.IPv4Address(value))
    value = value.removesuffix(".").encode("idna").decode("ascii").lower()
    if len(value) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in value.split(".")
    ):
        raise ValueError()
    return value


def routes(server):
    result = {}
    labels = set()
    for line in server["routes"].splitlines():
        if not line.strip():
            continue
        label, _, template = line.partition("|")
        label, template = label.strip(), template.strip()
        try:
            url = urlsplit(template)
            hostname(url.hostname or "")
            port = url.port
        except ValueError:
            raise Problem("invalid") from None
        if (
            not label
            or label.casefold() in labels
            or not template.startswith("vless://{id}@")
            or not port
            or "#" in template
            or template.count("{id}") != 1
            or any(c.isspace() or not c.isprintable() for c in template)
            or url.netloc.count("@") != 1
        ):
            raise Problem("invalid")
        flows = parse_qs(url.query, keep_blank_values=True).get("flow", [""])
        if len(flows) != 1 or flows[0] not in ("", "xtls-rprx-vision"):
            raise Problem("invalid")
        flow = flows[0]
        key = hashlib.sha256(template.encode()).hexdigest()[:16]
        if key in result:
            raise Problem("invalid")
        labels.add(label.casefold())
        result[key] = dict(id=key, name=label, template=template, flow=flow)
    return result


def settings(body):
    fields = "name provider host user identity config binary tag unit routes".split()
    try:
        s = {k: body.get(k, "").strip() for k in fields}
        s["host"] = hostname(s["host"])
        s["port"] = int(str(body["port"]))
    except (AttributeError, ValueError, KeyError):
        raise Problem("invalid") from None
    if (
        not 0 < len(s["name"]) <= 60
        or len(s["provider"]) > 60
        or not 1 <= s["port"] <= 65535
        or not re.fullmatch(r"[a-zA-Z_][\w.-]*", s["user"])
        or not re.fullmatch(r"[\w][\w.@-]*\.service", s["unit"])
        or not all(
            re.fullmatch(r"/[\w./+-]+", s[k]) and ".." not in Path(s[k]).parts
            for k in ("binary", "config")
        )
        or not s["config"].endswith(".json")
        or (s["identity"] and not s["identity"].startswith(("/", "~/")))
        or any(not s[k].isprintable() for k in fields if k != "routes")
    ):
        raise Problem("invalid")
    routes(s)
    return s


def request(s, op, **args):
    command = [
        "ssh",
        "-T",
        "-F",
        "/dev/null",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=6",
        "-oPreferredAuthentications=publickey",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        "-p",
        str(s["port"]),
        "-l",
        s["user"],
    ]
    if s["identity"]:
        identity = Path(s["identity"]).expanduser()
        if not identity.is_file():
            raise Problem("ssh")
        command += ["-oIdentitiesOnly=yes", "-i", str(identity)]
    command += ["--", s["host"], "python3 -"]
    modules = ["diagnostics.py" if op == "diagnostic" else "server_metrics.py", "remote.py"]
    program = "\n".join((ROOT / m).read_text() for m in modules)
    remote = {k: s[k] for k in ("config", "unit", "tag", "binary")}
    program += "\nmain(*json.loads(" + repr(json.dumps([remote, op, args])) + "))\n"
    try:
        out = subprocess.run(
            command,
            input=program.encode(),
            capture_output=True,
            check=True,
            timeout=140 if op in ("add", "delete", "access") else 45 if op == "diagnostic" else 24,
        )
        data = json.loads(out.stdout)
        if not isinstance(data, dict):
            raise ValueError()
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Problem("ssh")
    if "error" in data:
        raise Problem(data["error"])
    return data
