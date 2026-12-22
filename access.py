"""Per-profile policies and idempotent, per-server Xray reconciliation."""

import contextlib
from datetime import datetime, timezone

from connections import Problem


def _meter(event, delta):
    # History may be pruned independently. Only incoming deltas count against
    # a quota, including the first update of an existing bucket after a reset.
    return f"""
    CREATE TRIGGER IF NOT EXISTS access_meter_{event} AFTER {event} ON samples
    BEGIN
        UPDATE profile_access SET
            used = CASE WHEN monthly AND month < strftime('%Y-%m',NEW.time,'unixepoch')
                        THEN 0 ELSE used END + ({delta}),
            month = max(month, strftime('%Y-%m',NEW.time,'unixepoch'))
        WHERE id=NEW.id AND quota IS NOT NULL;
    END;
    """


def _import(event):
    # Unknown paused entries remain blocked, even after losing the panel DB.
    return f"""
    CREATE TRIGGER IF NOT EXISTS access_import_{event} AFTER {event} ON profiles
    WHEN NEW.state='paused'
    BEGIN
        INSERT INTO profile_access(id,blocked,paused) VALUES(NEW.id,1,1)
        ON CONFLICT(id) DO UPDATE SET
            blocked=CASE WHEN paused=0 AND target IS NOT 1 THEN 1 ELSE blocked END,
            paused=1;
    END;
    """


SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS profile_access(
    id TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '',
    quota INTEGER, used INTEGER NOT NULL DEFAULT 0, expires INTEGER,
    monthly INTEGER NOT NULL DEFAULT 0, month TEXT DEFAULT '',
    blocked INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,
    target INTEGER, error TEXT, retry_at INTEGER
);
CREATE TRIGGER IF NOT EXISTS access_active AFTER UPDATE OF state ON profiles
WHEN NEW.state IN ('ok','disabled','waiting')
BEGIN
    UPDATE profile_access SET paused=0 WHERE id=NEW.id AND paused=1;
END;
CREATE TRIGGER IF NOT EXISTS access_cleanup AFTER DELETE ON profiles
BEGIN
    DELETE FROM profile_access WHERE id=OLD.id;
END;
"""
    + _meter("INSERT", "NEW.down+NEW.up")
    + _meter("UPDATE", "NEW.down+NEW.up-OLD.down-OLD.up")
    + _import("INSERT")
    + _import("UPDATE")
)


def _month(now):
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")


def _status(row, now):
    if not row:
        return dict(
            group="",
            quota=None,
            used=0,
            monthly=False,
            expires=None,
            blocked=False,
            paused=False,
            reason=None,
            error=None,
        )
    used = 0 if row["monthly"] and row["month"] < _month(now) else row["used"]
    reason = None
    if row["blocked"]:
        reason = "blocked"
    elif row["expires"] and row["expires"] <= now:
        reason = "expired"
    elif row["quota"] and used >= row["quota"]:
        reason = "quota"
    return dict(
        group=row["label"],
        quota=row["quota"],
        used=used,
        monthly=bool(row["monthly"]),
        expires=row["expires"],
        blocked=bool(row["blocked"]),
        paused=bool(row["paused"]),
        reason=reason,
        error=row["error"],
    )


def annotate(db, profiles, now):
    rows = {r["id"]: r for r in db.execute("SELECT * FROM profile_access")}
    for p in profiles:
        p["access"] = _status(rows.get(p["id"]), now)


def denied(db, key, now):
    row = db.execute("SELECT * FROM profile_access WHERE id=?", (key,)).fetchone()
    status = _status(row, now)
    # Do not publish a cached link while a compensating request after an
    # interrupted write is still unconfirmed.
    return status["paused"] or bool(status["reason"]) or (row is not None and row["target"] is not None)


def _validate(body):
    ids, op = body.get("ids"), body.get("operation")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 200
        or not all(isinstance(k, str) and "." in k for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise Problem("invalid")
    if op not in ("update", "block", "unblock", "extend", "reset", "retry"):
        raise Problem("invalid")
    if op == "update":
        if not {"quota", "monthly", "expires", "group"}.intersection(body):
            raise Problem("invalid")
        for key, cap in (("quota", 2**53 - 1), ("expires", 253402300799)):
            value = body.get(key)
            if value is not None and (type(value) is not int or not 1 <= value <= cap):
                raise Problem("invalid")
        if type(body.get("monthly", False)) is not bool:
            raise Problem("invalid")
        group = body.get("group", "")
        if not isinstance(group, str) or len(group) > 64 or not group.isprintable() or "://" in group:
            raise Problem("invalid")
    if op == "extend" and (type(body.get("days")) is not int or not 1 <= body["days"] <= 3650):
        raise Problem("invalid")
    group_only = op == "update" and not {"quota", "monthly", "expires"}.intersection(body)
    if not group_only and body.get("confirmed") is not True:
        raise Problem("confirm")
    return ids, op, group_only


def _event(db, sid, now, code, name, outcome="ok"):
    db.execute(
        "INSERT INTO events(sid,time,category,code,subject,outcome) VALUES(?,?,'profile',?,?,?)",
        (sid, now, code, name, outcome),
    )


def _modify(db, key, op, body, now, group_only):
    row = db.execute("SELECT * FROM profiles WHERE id=? AND present=1", (key,)).fetchone()
    if not row or row["sid"] != key.partition(".")[0]:
        raise Problem("not_active")
    db.execute("INSERT OR IGNORE INTO profile_access(id) VALUES(?)", (key,))
    current = db.execute("SELECT * FROM profile_access WHERE id=?", (key,)).fetchone()
    p = _status(current, now)
    if op == "update":
        if body.get("quota") and row["state"] not in ("ok", "paused") and body["quota"] != p["quota"]:
            raise Problem("stats")
        for field in ("group", "quota", "expires", "monthly"):
            if field in body:
                p[field] = body[field]
        if not p["quota"]:
            p.update(used=0, monthly=False)
    elif op in ("block", "unblock"):
        p["blocked"] = op == "block"
    elif op == "reset":
        p["used"] = 0
    elif op == "extend":
        p["expires"] = max(now, p["expires"] or 0) + body["days"] * 86400
        if p["expires"] > 253402300799:
            raise Problem("invalid")
    db.execute(
        """UPDATE profile_access SET label=?,quota=?,used=?,monthly=?,month=?,expires=?,blocked=?
        WHERE id=?""",
        (
            p["group"].strip(),
            p["quota"],
            p["used"],
            p["monthly"],
            _month(now),
            p["expires"],
            p["blocked"],
            key,
        ),
    )
    if not group_only:
        db.execute("UPDATE profile_access SET error=NULL,retry_at=NULL WHERE id=?", (key,))
    _event(db, row["sid"], now, "access_changed", row["name"] or row["original"])


def write(panel, body, now):
    ids, op, group_only = _validate(body)
    groups = {}
    for key in ids:
        groups.setdefault(key.partition(".")[0], set()).add(key)
    # Validate all rows before committing any change. Never hold a SQLite
    # transaction or multiple node locks across an SSH request.
    with contextlib.ExitStack() as locks:
        for sid in sorted(groups):
            locks.enter_context(panel.exclusive(sid))
        with panel.transaction() as db:
            if not set(groups) <= panel.nodes().keys():
                raise Problem("not_active")
            for key in ids:
                _modify(db, key, op, body, now, group_only)
    errors = []
    if not group_only:
        for sid, keys in groups.items():
            try:
                error = enforce(panel, sid, now, keys)
            except Problem as exc:
                error = str(exc)
            if error:
                errors.append(dict(sid=sid, error=error))
    return dict(updated=len(ids), errors=errors)


def _pending(db, sid, now, keys):
    changes = {}
    rows = db.execute(
        """SELECT a.* FROM profile_access a JOIN profiles p ON a.id=p.id
                     WHERE p.sid=? AND p.present=1""",
        (sid,),
    ).fetchall()
    for row in rows:
        key = row["id"]
        if keys is not None and key not in keys:
            continue
        if row["monthly"] and row["month"] < _month(now):
            db.execute("UPDATE profile_access SET used=0,month=? WHERE id=?", (_month(now), key))
        target = bool(_status(row, now)["reason"])
        # If an SSH response was lost, issue the idempotent inverse operation
        # even when the last observed state (before the failure) looks right.
        if target == bool(row["paused"]) and row["target"] in (None, target):
            if row["error"] or row["target"] is not None:
                db.execute(
                    "UPDATE profile_access SET target=NULL,error=NULL,retry_at=NULL WHERE id=?", (key,)
                )
            continue
        if row["error"] and (not row["retry_at"] or row["retry_at"] > now):
            continue
        changes[key] = target
        db.execute("UPDATE profile_access SET target=? WHERE id=?", (target, key))
    return changes


def enforce(panel, sid, now, keys=None):
    """Call after a valid snapshot, outside panel.exclusive()."""
    with panel.exclusive(sid):
        with panel.transaction() as db:
            node = panel.nodes(sid)[sid]
            changes = _pending(db, sid, now, keys)
        if not changes:
            return None
        try:
            panel.remote(node, "access", changes={k.partition(".")[2]: v for k, v in changes.items()})
        except Problem as exc:
            code = str(exc)
            retry_at = now + 60 if code in ("ssh", "busy") else None
            with panel.transaction() as db:
                db.executemany(
                    "UPDATE profile_access SET error=?,retry_at=? WHERE id=?",
                    [(code, retry_at, k) for k in changes],
                )
                _event(db, sid, now, "access_failed", str(len(changes)), "failed")
            return code
        with panel.transaction() as db:
            for key, target in changes.items():
                db.execute(
                    "UPDATE profile_access SET paused=?,target=NULL,error=NULL,retry_at=NULL WHERE id=?",
                    (target, key),
                )
                state = "paused" if target else ("ok" if panel.demo else "waiting")
                db.execute(
                    """UPDATE profiles SET state=?,down=NULL,up=NULL,rate=NULL,seen=NULL
                              WHERE id=?""",
                    (state, key),
                )
                db.execute("DELETE FROM profile_rates WHERE id=?", (key,))
            _event(db, sid, now, "access_applied", str(len(changes)))
    return None
