"""One private feed per subscription. The feed server has no admin routes or SSH calls."""

import base64
import hmac
import re
import secrets
import uuid
from http.server import BaseHTTPRequestHandler
from urllib.parse import quote, urlsplit

import access
from connections import Problem, hostname, routes

SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
    slots INTEGER NOT NULL, version TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS destinations (
    sub TEXT NOT NULL, sid TEXT NOT NULL, profile TEXT NOT NULL,
    route TEXT NOT NULL, label TEXT NOT NULL, PRIMARY KEY(sub,sid)
);
CREATE INDEX IF NOT EXISTS profile_destinations ON destinations(profile);
CREATE INDEX IF NOT EXISTS server_destinations ON destinations(sid);
CREATE TABLE IF NOT EXISTS devices (
    sub TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL, first_seen INTEGER,
    last_seen INTEGER, blocked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(sub,id)
);
"""
PATH = re.compile(r"/sub/([A-Za-z0-9_-]{43})")


def origin(value):
    """The public origin is only used to construct links. It never controls the bind address."""
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or url.username is not None
        or not url.hostname
        or url.port == 0
        or not value.isascii()
        or any(ord(c) < 33 for c in value)
        or any(c in value for c in "?#\\")
    ):
        raise ValueError()
    host = hostname(url.hostname)
    if ":" in host:
        host = "[" + host + "]"
    return "https://" + host + (f":{url.port}" if url.port else "")


def keys(db, sid):
    return [
        r[0].split(".", 1)[1]
        for r in db.execute(
            """SELECT DISTINCT profile FROM destinations d JOIN subscriptions s ON d.sub=s.id
           WHERE sid=? AND enabled=1""",
            (sid,),
        )
    ]


def clean(value, size=48):
    if not isinstance(value, str):
        raise Problem("invalid")
    value = value.strip()
    if not 0 < len(value) <= size or not value.isprintable() or "://" in value:
        raise Problem("invalid")
    return value


def options(db, nodes, now):
    result = []
    for sid, n in nodes.items():
        choices = routes(n)
        profiles = []
        for p in db.execute("SELECT * FROM profiles WHERE present=1 AND sid=? ORDER BY rowid", (sid,)):
            profiles.append(
                dict(
                    id=p["id"],
                    name=p["name"] or p["original"],
                    route=p["route"],
                    blocked=p["state"] == "paused" or access.denied(db, p["id"], now),
                )
            )
        result.append(
            dict(
                id=sid,
                name=n["name"],
                profiles=profiles,
                online=n["online"],
                routes=[dict(id=k, name=r["name"]) for k, r in choices.items()],
            )
        )
    return result


def read(panel, db, nodes, now):
    items = []
    for r in db.execute("SELECT id,title,slots,version,enabled FROM subscriptions ORDER BY rowid DESC"):
        dest = [
            dict(i)
            for i in db.execute(
                "SELECT sid,profile,route,label FROM destinations WHERE sub=? ORDER BY rowid", (r["id"],)
            )
        ]
        devices = [
            dict(i)
            for i in db.execute(
                "SELECT id,label,first_seen,last_seen,blocked FROM devices WHERE sub=? ORDER BY last_seen DESC",
                (r["id"],),
            )
        ]
        items.append(dict(r, destinations=dest, devices=devices))
    return dict(
        subscriptions=items, servers=options(db, nodes, now), origin=panel.feed_origin, demo=panel.demo
    )


def save_destinations(db, sub, nodes, destinations):
    if not isinstance(destinations, list) or not 1 <= len(destinations) <= 100:
        raise Problem("invalid")
    db.execute("DELETE FROM destinations WHERE sub=?", (sub,))
    seen = set()
    for d in destinations:
        sid = d["sid"]
        if sid in seen or sid not in nodes or d["route"] not in routes(nodes[sid]):
            raise Problem("template")
        seen.add(sid)
        if not db.execute(
            "SELECT 1 FROM profiles WHERE id=? AND sid=? AND present=1", (d["profile"], sid)
        ).fetchone():
            raise Problem("not_active")
        db.execute(
            "INSERT INTO destinations VALUES(?,?,?,?,?)",
            (sub, sid, d["profile"], d["route"], clean(d["label"])),
        )


def write(panel, db, nodes, body, now):
    op = body["operation"]
    sub = body.get("id")
    version = secrets.token_hex(10)
    if sub is None and op == "save":
        sub = secrets.token_hex(12)
        db.execute(
            "INSERT INTO subscriptions VALUES(?,?,?,?,?,1)",
            (sub, "", secrets.token_urlsafe(32), 0, version),
        )
    row = db.execute("SELECT * FROM subscriptions WHERE id=?", (sub,)).fetchone()
    if not row or (body.get("id") is not None and row["version"] != body.get("version")):
        raise Problem("conflict")
    if op == "save":
        slots = body["slots"]
        if type(slots) is not int or not 0 <= slots <= 100:
            raise Problem("invalid")
        count = db.execute("SELECT count(*) FROM devices WHERE sub=? AND blocked=0", (sub,)).fetchone()[
            0
        ]
        if slots and slots < count:
            raise Problem("slots")
        save_destinations(db, sub, nodes, body["destinations"])
        db.execute(
            "UPDATE subscriptions SET title=?,slots=? WHERE id=?", (clean(body["title"], 80), slots, sub)
        )
    elif op == "link":
        if not panel.feed_origin or not row["enabled"]:
            raise Problem("disabled")
        return {"url": panel.feed_origin + "/sub/" + row["token"]}
    elif op == "export":
        if not row["enabled"]:
            raise Problem("disabled")
        return {"text": bundle(panel, db, nodes, sub, now)}
    elif op == "rotate":
        db.execute("UPDATE subscriptions SET token=? WHERE id=?", (secrets.token_urlsafe(32), sub))
    elif op in ("pause", "resume"):
        db.execute("UPDATE subscriptions SET enabled=? WHERE id=?", (int(op == "resume"), sub))
    elif op == "delete":
        for table in ("destinations", "devices"):
            db.execute("DELETE FROM " + table + " WHERE sub=?", (sub,))
        db.execute("DELETE FROM subscriptions WHERE id=?", (sub,))
    elif op in ("block", "allow", "rename", "forget"):
        dev = (sub, body["device"])
        device = db.execute("SELECT * FROM devices WHERE sub=? AND id=?", dev).fetchone()
        if not device:
            raise Problem("conflict")
        if op == "rename":
            db.execute("UPDATE devices SET label=? WHERE sub=? AND id=?", (clean(body["label"]), *dev))
        elif op == "forget":
            db.execute("DELETE FROM devices WHERE sub=? AND id=?", dev)
        else:
            if op == "allow" and device["blocked"] and full(db, row):
                raise Problem("slots")
            db.execute("UPDATE devices SET blocked=? WHERE sub=? AND id=?", (int(op == "block"), *dev))
    else:
        raise Problem("invalid")
    db.execute("UPDATE subscriptions SET version=? WHERE id=?", (version, sub))
    return dict(id=sub)


def bundle(panel, db, nodes, sub, now):
    entries = db.execute(
        """SELECT d.*,p.state FROM destinations d JOIN profiles p
        ON p.id=d.profile AND p.sid=d.sid WHERE d.sub=? AND p.present=1 ORDER BY d.rowid""",
        (sub,),
    )
    links = []
    for d in entries:
        node = nodes.get(d["sid"])
        if (
            not node
            or not node["online"]
            or d["state"] == "paused"
            or access.denied(db, d["profile"], now)
        ):
            continue
        route = routes(node).get(d["route"])
        key = d["profile"].split(".", 1)[1]
        value = panel.feed_cache.get(d["sid"], {}).get(key)
        if panel.demo:
            value = panel.remote(node, "link", key=key)["credential"]
        if route and value:
            try:
                credential = str(uuid.UUID(value))
            except (TypeError, AttributeError, ValueError):
                continue
            links.append(
                route["template"].replace("{id}", credential) + "#" + quote(d["label"], safe="")
            )
    if not links:
        raise Problem("unavailable")
    return "\n".join(links) + "\n"


def full(db, row):
    return (
        row["slots"]
        and db.execute(
            "SELECT count(*) FROM devices WHERE sub=? AND blocked=0", (row["id"],)
        ).fetchone()[0]
        >= row["slots"]
    )


def register(db, row, hwid, now):
    if not hwid and not row["slots"]:
        return
    if not hwid or not re.fullmatch(r"[!-~]{1,256}", hwid):
        raise Problem("denied")
    sub = row["id"]
    key = hmac.digest(sub.encode(), hwid.encode(), "sha256").hex()
    existing = db.execute("SELECT * FROM devices WHERE sub=? AND id=?", (sub, key)).fetchone()
    if existing:
        if existing["blocked"]:
            raise Problem("denied")
        if now - existing["last_seen"] >= 60:
            db.execute("UPDATE devices SET last_seen=? WHERE sub=? AND id=?", (now, sub, key))
    elif (
        full(db, row)
        or db.execute("SELECT count(*) FROM devices WHERE sub=?", (sub,)).fetchone()[0] >= 500
    ):
        raise Problem("denied")
    else:
        db.execute(
            "INSERT INTO devices VALUES(?,?,?,?,?,0)", (sub, key, "Устройство " + key[:6], now, now)
        )


def deliver(panel, token, hwid, now):
    with panel.transaction() as db:
        row = db.execute("SELECT * FROM subscriptions WHERE token=? AND enabled=1", (token,)).fetchone()
        if not row:
            raise Problem("denied")
        register(db, row, hwid, now)
        text = bundle(panel, db, panel.nodes(), row["id"], now)
        return base64.b64encode(text.encode())


class FeedHandler(BaseHTTPRequestHandler):
    """A dedicated loopback listener for an HTTPS reverse proxy. No admin APIs."""

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def send(self, status, data=b""):
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        import time

        match = PATH.fullmatch(self.path)
        if not match or len(self.headers.get_all("X-HWID", [])) > 1:
            return self.send(404)
        try:
            payload = deliver(self.server.panel, match[1], self.headers.get("X-HWID"), int(time.time()))
        except Problem as e:
            return self.send(503 if str(e) == "unavailable" else 404)
        return self.send(200, payload)
