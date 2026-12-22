"""Local administrator panel. Run python3 panel.py --help."""

import argparse
import base64
import contextlib
import getpass
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

import access
import analytics
import connections
import history
import monitoring
import subscriptions
from connections import Problem, routes
from server_metrics import metrics

STATIC = Path(__file__).resolve().parent / "static"
PAGES = {
    "/": "index.html",
    "/manage": "manage.html",
    "/servers": "servers.html",
    "/tools": "tools.html",
    "/subscriptions": "subscriptions.html",
}


def clock():
    return int(time.time())


def public_routes(server):
    return [dict(id=k, name=r["name"]) for k, r in routes(server).items()]


def event(db, sid, category, code, subject=None, outcome=None):
    db.execute(
        "INSERT INTO events(sid,time,category,code,subject,outcome) VALUES(?,?,?,?,?,?)",
        (sid, clock(), category, code, subject, outcome),
    )


class Panel:
    def __init__(self, path, demo=False):
        self.demo = demo
        self.feed_cache = {}
        self.feed_origin = None
        self.lock = threading.RLock()
        self.operations = weakref.WeakValueDictionary()
        self.previous = {}
        self.db = sqlite3.connect(":memory:" if demo else path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            history.SCHEMA + monitoring.SCHEMA + access.SCHEMA + analytics.SCHEMA + subscriptions.SCHEMA
        )
        if demo:
            import demo as fixtures

            with self.db:
                self.demo_time = clock()
                fixtures.seed(self.db, self.demo_time)

    @contextlib.contextmanager
    def transaction(self):
        with self.lock, self.db:
            yield self.db

    @contextlib.contextmanager
    def exclusive(self, sid):
        with self.lock:
            guard = self.operations.setdefault(sid, threading.Lock())
        if not guard.acquire(timeout=3):
            raise Problem("busy")
        try:
            yield
        finally:
            guard.release()

    def nodes(self, scope="all"):
        result = {}
        with self.lock:
            for r in self.db.execute("SELECT * FROM nodes ORDER BY rowid"):
                if scope not in ("all", r["sid"]):
                    continue
                node = json.loads(r["config"])
                online = self.demo or bool(
                    r["updated"]
                    and clock() - r["updated"] < 45
                    and r["issue"] not in ("Нет связи по SSH", "Нет замера")
                )
                node.setdefault("revision", "initial")
                issue = r["issue"]
                if r["updated"] and not online and not issue:
                    issue = "Нет свежего замера"
                node.update(online=online, time=r["updated"], issue=issue)
                result[r["sid"]] = node
        if not result and scope != "all":
            raise Problem("invalid")
        return result

    def configure(self, body):
        if self.demo:
            raise Problem("demo")
        op = body["operation"]
        sid = body.get("id") or secrets.token_hex(10)
        if not re.fullmatch("[a-f0-9]{20}", sid):
            raise Problem("invalid")
        with self.exclusive(sid):
            if op == "check":
                result = connections.request(connections.settings(body), "snapshot")
                if result.get("xray_error"):
                    raise Problem("config")
                return dict(
                    count=len(result["profiles"]),
                    stats=result["stats"]
                    and all(r["state"] in ("ok", "paused") for r in result["profiles"]),
                )
            with self.transaction() as db:
                nodes = self.nodes()
                if body.get("id") and sid not in nodes:
                    raise Problem("invalid")
                if body.get("revision") is not None and (
                    sid not in nodes or body["revision"] != nodes[sid]["revision"]
                ):
                    raise Problem("conflict")
                if op == "remove" and sid in nodes:
                    self.detach(db, sid)
                    self.previous.pop(sid, None)
                    return {}
                if op != "save":
                    raise Problem("invalid")
                node = dict(connections.settings(body), id=sid, revision=secrets.token_hex(8))

                def address(n):
                    return connections.hostname(n["host"]), n["port"], n["unit"]

                for key, other in nodes.items():
                    # A blank tag selects the only VLESS inbound on this service.
                    same_inbound = not node["tag"] or not other["tag"] or node["tag"] == other["tag"]
                    if key != sid and (
                        other["name"].casefold() == node["name"].casefold()
                        or (address(node) == address(other) and same_inbound)
                    ):
                        raise Problem("duplicate")
                if sid in nodes and (
                    address(nodes[sid]) != address(node)
                    or nodes[sid]["config"] != node["config"]
                    or nodes[sid]["tag"] != node["tag"]
                ):
                    # An address change can point to an unrelated machine. Keep identities separate.
                    self.detach(db, sid)
                    self.previous.pop(sid, None)
                    sid = node["id"] = secrets.token_hex(10)
                if sid in nodes and all(
                    nodes[sid][key] == node[key] for key in ("user", "identity", "binary")
                ):
                    db.execute("UPDATE nodes SET config=? WHERE sid=?", (json.dumps(node), sid))
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO nodes(sid,config) VALUES(?,?)", (sid, json.dumps(node))
                    )
                    self.previous.pop(sid, None)
            return dict(id=sid)

    def detach(self, db, sid):
        self.feed_cache.pop(sid, None)
        db.execute("DELETE FROM destinations WHERE sid=?", (sid,))
        analytics.detach(db, sid)
        db.execute("DELETE FROM nodes WHERE sid=?", (sid,))
        db.execute("DELETE FROM alerts WHERE sid=?", (sid,))
        db.execute("DELETE FROM pending WHERE sid=?", (sid,))

    def sync(self, sid):
        with self.exclusive(sid):
            node = self.nodes(sid)[sid]
            try:
                with self.transaction() as db:
                    requested = subscriptions.keys(db, sid)
                data = connections.request(node, "snapshot", subscription_keys=requested)
                credentials = data.pop("credentials", {})
                load = metrics(data["raw"], self.previous.get(sid) if node["online"] else None)
                with self.transaction() as db:
                    issue = None
                    monitoring.record(db, sid, load, clock(), event)
                    if data.get("xray_error"):
                        issue = "Проверьте Xray"
                        db.execute(
                            "UPDATE profiles SET state='unavailable',rate=NULL,down=NULL,up=NULL WHERE sid=?",
                            (sid,),
                        )
                    else:
                        old = db.execute(
                            "SELECT generation FROM profiles WHERE sid=? AND present=1 AND generation IS NOT NULL LIMIT 1",
                            (sid,),
                        ).fetchone()
                        if old and old[0] != data["generation"]:
                            event(db, sid, "service", "xray_restarted")
                        history.record(db, sid, data, clock(), previous_raw=self.previous.get(sid))
                        # SSH may have disconnected after Xray accepted a new client.
                        for pending in db.execute(
                            "SELECT * FROM pending WHERE sid=?", (sid,)
                        ).fetchall():
                            matches = db.execute(
                                "SELECT id FROM profiles WHERE sid=? AND original=? AND present=1",
                                (sid, pending["token"]),
                            ).fetchall()
                            if len(matches) == 1:
                                db.execute(
                                    "UPDATE profiles SET name=?,route=? WHERE id=?",
                                    (pending["name"], pending["route"], matches[0]["id"]),
                                )
                                db.execute(
                                    "DELETE FROM pending WHERE sid=? AND token=?",
                                    (sid, pending["token"]),
                                )
                                event(db, sid, "profile", "profile_added", pending["name"])
                        if any(p["state"] not in ("ok", "paused") for p in data["profiles"]):
                            issue = "Проверьте счётчики Xray"
                    if not node["online"]:
                        event(db, sid, "service", "collection_ready")
                    if issue and issue != node["issue"]:
                        event(db, sid, "service", "service_stats_lost", issue, "failed")
                    elif not issue and node["online"] and node["issue"]:
                        event(db, sid, "service", "service_stats_ready")
                    db.execute(
                        "UPDATE nodes SET updated=?,issue=?,load=? WHERE sid=?",
                        (clock(), issue, json.dumps(load), sid),
                    )
                    self.feed_cache[sid] = credentials
                self.previous[sid] = data["raw"]
            except Exception as exc:
                self.previous.pop(sid, None)
                issue = "Нет связи по SSH" if str(exc) == "ssh" else "Нет замера"
                with self.transaction() as db:
                    if issue != node["issue"]:
                        event(db, sid, "service", "collection_lost", issue, "failed")
                    db.execute("UPDATE nodes SET issue=? WHERE sid=?", (issue, sid))

                return False
        return not data.get("xray_error")

    def monitor(self):
        workers = {}

        def poll(sid):
            while True:
                started = time.monotonic()
                try:
                    if self.sync(sid):
                        access.enforce(self, sid, clock())
                except Problem as exc:
                    if str(exc) != "busy":
                        return
                time.sleep(max(1, 10 - time.monotonic() + started))

        cleanup = 0
        while not self.demo:
            workers = {sid: worker for sid, worker in workers.items() if worker.is_alive()}
            for sid in self.nodes():
                if sid not in workers:
                    workers[sid] = threading.Thread(target=poll, args=(sid,), daemon=True)
                    workers[sid].start()
            if clock() > cleanup:
                with self.transaction() as db:
                    analytics.archive(db, clock())
                    db.execute("DELETE FROM samples WHERE time<?", (clock() - 15 * 86400,))
                    db.execute("DELETE FROM host_minutes WHERE time<?", (clock() - 31 * 86400,))
                    db.execute("DELETE FROM events WHERE time<?", (clock() - 90 * 86400,))
                    db.execute("DELETE FROM profiles WHERE sid NOT IN (SELECT sid FROM nodes)")
                    db.execute("DELETE FROM profile_rates WHERE id NOT IN (SELECT id FROM profiles)")
                cleanup = clock() + 3600
            time.sleep(2)

    def read(self, path, q):
        sid = q.get("server", "all")
        with self.transaction() as db:
            nodes = self.nodes(sid)
            if path == "/api/analytics":
                return analytics.read(db, nodes, q, self.demo_time if self.demo else clock())
            if path == "/api/subscriptions":
                return subscriptions.read(self, db, self.nodes(), clock())
            if path == "/api/servers":
                return dict(servers=list(nodes.values()), demo=self.demo)
            if path == "/api/dashboard":
                data = history.dashboard(
                    db,
                    nodes,
                    q.get("period", "day"),
                    q.get("profile", "all"),
                    self.demo_time if self.demo else clock(),
                )
                access.annotate(db, data["profiles"], clock())
                for summary in data["by_server"]:
                    node = nodes[summary["id"]]
                    summary.update(
                        online=node["online"],
                        issue=node["issue"],
                        alerts=monitoring.warnings(db, node["id"]) if node["online"] else [],
                    )
                if data["selection"] != "all":
                    data["settings"] = dict(routes=public_routes(nodes[data["selection"].split(".")[0]]))
                return data
            if path == "/api/managed":
                editable = []
                for r in db.execute(
                    "SELECT * FROM profiles WHERE present=1 AND " + history.scope(nodes), tuple(nodes)
                ):
                    choices = public_routes(nodes[r["sid"]])
                    route = (
                        r["route"]
                        if any(c["id"] == r["route"] for c in choices)
                        else (choices[0]["id"] if choices else None)
                    )
                    editable.append(
                        dict(
                            id=r["id"],
                            name=r["name"] or r["original"],
                            default_name=r["original"],
                            route=route,
                            routes=choices,
                        )
                    )
                pending = [
                    dict(id=r["token"], name=r["name"], route=r["route"], ready=False)
                    for r in db.execute("SELECT * FROM pending WHERE sid=?", (sid,))
                ]
                return dict(
                    editable=editable,
                    profiles=pending,
                    routes=public_routes(nodes[sid]) if sid in nodes else [],
                )
            if path == "/api/events":
                return history.events(db, nodes, q.get("category", "all"), q.get("before"))
            if path == "/api/comparison":
                return history.comparison(
                    db,
                    nodes,
                    q.get("period", "day"),
                    (self.demo_time if self.demo else clock()) // 60 * 60,
                )
            if path == "/api/server-load":
                loads = {r["sid"]: r["load"] for r in db.execute("SELECT sid,load FROM nodes")}
                return dict(
                    servers=[
                        dict(
                            id=k,
                            name=n["name"],
                            provider=n["provider"],
                            issue=n["issue"],
                            alerts=monitoring.warnings(db, k) if n["online"] else [],
                            history=monitoring.series(db, k, self.demo_time if self.demo else clock())
                            if sid != "all"
                            else None,
                            load=json.loads(loads[k]) if n["online"] and loads[k] else None,
                        )
                        for k, n in nodes.items()
                    ]
                )
            raise Problem("invalid")

    def remote(self, node, op, **args):
        if self.demo:
            if op == "access":
                return {}
            if op == "diagnostic":
                return {
                    "stages": [
                        dict(key=k, status="ok", ms=15) for k in ("tcp", "tls", "client", "request")
                    ]
                }
            return dict(
                credential=str(
                    uuid.uuid5(uuid.NAMESPACE_DNS, node["id"] + args.get("email", args.get("key", "")))
                ),
                key=args.get("email", "test"),
            )
        return connections.request(node, op, **args)

    def write(self, path, q, body):
        if path == "/api/servers":
            return self.configure(body)
        if path == "/api/access":
            return access.write(self, body, clock())
        if path == "/api/subscriptions":
            with self.transaction() as db:
                return subscriptions.write(self, db, self.nodes(), body, clock())
        sid = q["server"]
        if sid == "all":
            raise Problem("invalid")
        self.nodes(sid)
        with self.exclusive(sid):
            node = self.nodes(sid)[sid]
            if path == "/api/analytics":
                with self.transaction() as db:
                    return analytics.write(
                        db, {sid: node}, body, self.demo_time if self.demo else clock()
                    )
            if body.get("revision") is not None and body["revision"] != node["revision"]:
                raise Problem("conflict")
            if path == "/api/provision":
                if body.get("operation") == "dismiss":
                    with self.transaction() as db:
                        db.execute("DELETE FROM pending WHERE sid=? AND token=?", (sid, body["id"]))
                    return {}
                return self.add(node, body)
            if path not in ("/api/profile", "/api/diagnostic"):
                raise Problem("invalid")
            key = body["id"]
            with self.transaction() as db:
                row = db.execute(
                    "SELECT * FROM profiles WHERE sid=? AND id=? AND present=1", (sid, key)
                ).fetchone()
            if not row:
                raise Problem("not_active")
            op = "diagnostic" if path == "/api/diagnostic" else body["operation"]
            name = (body.get("name") or row["name"] or row["original"]).strip()
            if op == "edit" or (op == "link" and body.get("name")):
                validate_name(name)
            remote_key = key.split(".", 1)[1]
            if op == "delete":
                if body.get("confirmed") is not True:
                    raise Problem("confirm")
                try:
                    self.remote(node, "delete", key=remote_key)
                except Problem:
                    with self.transaction() as db:
                        event(db, sid, "profile", "profile_delete_failed", name, "failed")
                    raise
                with self.transaction() as db:
                    db.execute("UPDATE profiles SET present=0 WHERE id=?", (key,))
                    db.execute("DELETE FROM destinations WHERE profile=?", (key,))
                    self.feed_cache.get(sid, {}).pop(remote_key, None)
                    event(db, sid, "profile", "profile_deleted", name)
                return {}
            route = routes(node).get(body.get("route"))
            if op == "edit" and (route or not body.get("route")):
                with self.transaction() as db:
                    db.execute(
                        "UPDATE profiles SET name=?,route=? WHERE id=?", (name, body.get("route"), key)
                    )
                    event(db, sid, "profile", "profile_edited", name)
                return {}
            if not route or op not in ("link", "diagnostic"):
                raise Problem("template")
            with self.transaction() as db:
                if access.denied(db, key, clock()):
                    raise Problem("blocked")
            result = self.remote(node, "link", key=remote_key)
            link = make_link(route, result, name)
            if op == "link":
                return link
            try:
                report = self.remote(node, "diagnostic", link=link)
            except Problem:
                with self.transaction() as db:
                    event(db, sid, "diagnostic", "route_checked", name, "failed")
                raise
            stages = [dict(key="profile", status="ok")] + report["stages"]
            passed = stages[-1]["key"] == "request" and stages[-1]["status"] == "ok"
            with self.transaction() as db:
                event(db, sid, "diagnostic", "route_checked", name, "ok" if passed else "failed")
            return dict(passed=passed, stages=stages)

    def add(self, node, body):
        sid, token = node["id"], body["id"]
        if body.get("confirmed") is not True:
            raise Problem("confirm")
        if not re.fullmatch("panel-[0-9a-f]{24}", token) or body.get("operation") != "add":
            raise Problem("invalid")
        with self.transaction() as db:
            pending = db.execute(
                "SELECT * FROM pending WHERE sid=? AND token=?", (sid, token)
            ).fetchone()
            # A late retry can arrive after a poll has already reconciled the request.
            completed = db.execute(
                "SELECT id,name,route FROM profiles WHERE sid=? AND original=? AND present=1",
                (sid, token),
            ).fetchone()
            source = completed or pending or body
            name = source["name"].strip()
            route = routes(node).get(source["route"])
            validate_name(name)
            if not route:
                raise Problem("template")
            if completed and access.denied(db, completed["id"], clock()):
                raise Problem("blocked")
            if not completed:
                db.execute(
                    "INSERT OR IGNORE INTO pending VALUES(?,?,?,?)", (sid, token, name, route["id"])
                )
        if completed:
            result = self.remote(node, "link", key=completed["id"].split(".", 1)[1])
            return make_link(route, result, name)
        try:
            result = self.remote(node, "add", email=token, flow=route["flow"])
        except Problem:
            with self.transaction() as db:
                event(db, sid, "profile", "profile_add_failed", name, "failed")
            raise
        key = sid + "." + result["key"]
        with self.transaction() as db:
            db.execute(
                """INSERT INTO profiles(sid,id,original,name,route,transport,state) VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET name=excluded.name, route=excluded.route, present=1""",
                (sid, key, token, name, route["id"], "VLESS", "waiting"),
            )
            db.execute("DELETE FROM pending WHERE sid=? AND token=?", (sid, token))
            event(db, sid, "profile", "profile_added", name)
        return make_link(route, result, name)


def validate_name(name):
    if (
        not 0 < len(name) <= 80
        or not name.isprintable()
        or "://" in name
        or re.search(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", name, re.I)
    ):
        raise Problem("invalid")


def make_link(route, result, name):
    return (
        route["template"].replace("{id}", str(uuid.UUID(result["credential"])))
        + "#"
        + quote(name, safe="")
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
        )
        if status == 401:
            self.send_header("WWW-Authenticate", 'Basic realm="Space VPN", charset="UTF-8"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        host = self.headers.get("Host", "")
        if host not in {f"{h}:{self.server.server_port}" for h in ("localhost", "127.0.0.1")}:
            return self.respond(403, {})
        if self.server.auth and not hmac.compare_digest(
            self.headers.get("Authorization", "").encode(), self.server.auth
        ):
            return self.respond(401, {})
        try:
            url = urlsplit(self.path)
            path, q = url.path, dict(parse_qsl(url.query))
            if self.command == "POST":
                n = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < n <= 32768
                    or self.headers.get_content_type() != "application/json"
                    or self.headers.get("Origin") != "http://" + host
                ):
                    return self.respond(403, {})
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict):
                    raise Problem("invalid")
                result = self.server.panel.write(path, q, body)
                if isinstance(result, str):
                    return self.respond(200, result.encode(), "text/plain; charset=utf-8")
            elif path.startswith("/api/"):
                result = self.server.panel.read(path, q)
            else:
                name = PAGES.get(path, path[1:])
                file = STATIC / name
                if (
                    not re.fullmatch(r"[a-zA-Z0-9_-]+\.(html|css|js|woff2|svg)", name)
                    or not file.is_file()
                ):
                    return self.respond(404, {})
                return self.respond(
                    200, file.read_bytes(), mimetypes.guess_type(name)[0] or "application/octet-stream"
                )
            self.respond(200, result)
        except Problem as exc:
            self.respond(400, dict(error=str(exc)))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            self.respond(400, dict(error="invalid"))

    do_POST = do_GET


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=18976)
    parser.add_argument("--data", type=Path, default=Path.home() / ".space-vpn-panel")
    parser.add_argument("--subscription-url", type=subscriptions.origin, metavar="HTTPS_ORIGIN")
    parser.add_argument("--subscription-port", type=int, default=18977)
    args = parser.parse_args()
    if args.demo and args.subscription_url:
        parser.error("В деморежиме внешние ссылки отключены.")
    if not 0 <= args.subscription_port <= 65535:
        parser.error("Проверьте порт подписок.")
    os.umask(0o077)
    auth = None
    if not args.demo:
        password = os.environ.pop("PANEL_PASSWORD", None) or getpass.getpass(
            "Пароль для входа в панель (admin, от 12 символов) "
        )
        if len(password) < 12:
            parser.error("Нужно хотя бы 12 символов")
        auth = b"Basic " + base64.b64encode(("admin:" + password).encode())
        args.data.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.ExitStack() as stack:
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", args.port), Handler))
        server.auth = auth
        server.panel = Panel(args.data / "panel.sqlite", args.demo)
        if args.subscription_url or args.demo:
            feed = stack.enter_context(
                ThreadingHTTPServer(
                    ("127.0.0.1", 0 if args.demo else args.subscription_port), subscriptions.FeedHandler
                )
            )
            feed.panel = server.panel
            server.panel.feed_origin = args.subscription_url or f"http://127.0.0.1:{feed.server_port}"
            threading.Thread(target=feed.serve_forever, daemon=True).start()
            stack.callback(feed.shutdown)
        if not args.demo:
            threading.Thread(target=server.panel.monitor, daemon=True).start()
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
