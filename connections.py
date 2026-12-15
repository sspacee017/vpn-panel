"""Validate administrator settings and send a fixed Python program over SSH."""

import hashlib
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent


class Problem(Exception):
    pass


def routes(server):
    result = {}
    for line in server["routes"].splitlines():
        if not line.strip():
            continue
        label, template = (v.strip() for v in line.split("|", 1))
        url = urlsplit(template)
        if (
            not label
            or not template.startswith("vless://{id}@")
            or not url.hostname
            or not url.port
            or url.fragment
            or template.count("{id}") != 1
            or any(c.isspace() for c in template)
            or url.netloc.count("@") != 1
        ):
            raise Problem("invalid")
        flow = parse_qs(url.query).get("flow", [""])[0]
        if flow not in ("", "xtls-rprx-vision"):
            raise Problem("invalid")
        key = hashlib.sha256(template.encode()).hexdigest()[:16]
        result[key] = dict(id=key, name=label, template=template, flow=flow)
    return result


def settings(body):
    fields = "name provider host user identity config binary tag unit routes".split()
    s = {k: body.get(k, "").strip() for k in fields}
    s["port"] = int(body["port"])
    if (
        not 0 < len(s["name"]) <= 60
        or not 1 <= s["port"] <= 65535
        or not re.fullmatch(r"[a-zA-Z0-9:][a-zA-Z0-9.:-]{0,252}", s["host"])
        or not re.fullmatch(r"[a-zA-Z_][\w.-]*", s["user"])
        or not re.fullmatch(r"[\w][\w.@-]*\.service", s["unit"])
        or not all(re.fullmatch(r"/[\w./+-]+", s[k]) for k in ("binary", "config"))
        or not s["config"].endswith(".json")
        or (s["identity"] and not s["identity"].startswith(("/", "~/")))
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
        "-oForwardAgent=no",
        "-p",
        str(s["port"]),
        "-l",
        s["user"],
    ]
    if s["identity"]:
        command += ["-oIdentitiesOnly=yes", "-i", str(Path(s["identity"]).expanduser())]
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
            timeout=140 if op in ("add", "delete") else 45 if op == "diagnostic" else 24,
        )
        data = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Problem("ssh")
    if "error" in data:
        raise Problem(data["error"])
    return data
