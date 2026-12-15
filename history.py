"""Profile counters and history. All keys are scoped to a server."""

from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (sid TEXT PRIMARY KEY, config TEXT, updated INTEGER, issue TEXT, load TEXT);
CREATE TABLE IF NOT EXISTS profiles (
    sid TEXT, id TEXT PRIMARY KEY, original TEXT, name TEXT, route TEXT, transport TEXT,
    state TEXT, seen INTEGER, measured INTEGER, generation TEXT, down INTEGER, up INTEGER,
    rate REAL, present INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS by_node ON profiles(sid,present);
CREATE TABLE IF NOT EXISTS samples (
    sid TEXT, id TEXT, time INTEGER, down INTEGER, up INTEGER, PRIMARY KEY(id,time)
);
CREATE INDEX IF NOT EXISTS by_time ON samples(sid,time);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, sid TEXT, time INTEGER, category TEXT, code TEXT, subject TEXT, outcome TEXT
);
CREATE TABLE IF NOT EXISTS pending (sid TEXT, token TEXT, name TEXT, route TEXT, PRIMARY KEY(sid,token));
"""


def record(db, sid, data, now):
    old = {r["id"]: r for r in db.execute("SELECT * FROM profiles WHERE sid=?", (sid,))}
    db.execute("UPDATE profiles SET present=0 WHERE sid=?", (sid,))
    for row in data["profiles"]:
        key = sid + "." + row["key"]
        last = old.get(key)
        rate = seen = None
        if row["state"] == "ok" and last and last["down"] is not None and last["present"]:
            seconds = now - last["measured"]
            down, up = row["down"] - last["down"], row["up"] - last["up"]
            if 0 < seconds <= 45 and min(down, up) >= 0 and last["generation"] == data["generation"]:
                minute = now // 60 * 60
                db.execute(
                    """INSERT INTO samples VALUES(?,?,?,?,?)
                    ON CONFLICT(id,time) DO UPDATE SET down=down+excluded.down,up=up+excluded.up""",
                    (sid, key, minute, down, up),
                )
                rate = (down + up) / seconds
                if down + up:
                    seen = now
        db.execute(
            """INSERT INTO profiles(sid,id,original,transport,state,seen,measured,generation,down,up,rate)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            original=excluded.original,transport=excluded.transport,state=excluded.state,present=1,
            seen=coalesce(excluded.seen,seen),measured=excluded.measured,generation=excluded.generation,
            down=excluded.down,up=excluded.up,rate=excluded.rate""",
            (
                sid,
                key,
                row["name"],
                data["transport"],
                row["state"],
                seen,
                now,
                data["generation"],
                row.get("down"),
                row.get("up"),
                rate,
            ),
        )


def scope(nodes):
    return "sid IN (" + ",".join("?" for _ in nodes) + ")"


def dashboard(db, nodes, period, selection, now):
    count, step = {"hour": (60, 60), "day": (96, 900), "week": (168, 3600)}[period]
    start = now // 60 * 60 - count * step + 60
    where = scope(nodes)
    rows = db.execute(
        "SELECT * FROM profiles WHERE present=1 AND " + where + " ORDER BY sid,rowid", tuple(nodes)
    ).fetchall()
    if not any(r["id"] == selection for r in rows):
        selection = "all"
    chart = [None] * count
    totals = {}
    for key, bucket, down, up in db.execute(
        """
        SELECT id,(time-?)/?,sum(down),sum(up) FROM samples WHERE time>=? AND time<=? AND
        """
        + where
        + " GROUP BY id,2",
        (start, step, start, now, *nodes),
    ):
        volume = totals.setdefault(key, [0, 0])
        volume[0] += down
        volume[1] += up
        if selection in ("all", key):
            point = chart[bucket] or [0, 0]
            chart[bucket] = [point[0] + up, point[1] + down]
    profiles = []
    for r in rows:
        node = nodes[r["sid"]]
        state = r["state"] if node["online"] else "unavailable"
        down, up = totals.get(r["id"], (None, None))
        profiles.append(
            dict(
                id=r["id"],
                server=node["name"],
                sid=r["sid"],
                name=r["name"] or r["original"],
                default_name=r["original"],
                transport=r["transport"],
                seen=r["seen"],
                measured=r["measured"],
                state=state,
                recent=bool(state == "ok" and r["seen"] and now - r["seen"] <= 60),
                down=down,
                up=up,
                rate=r["rate"] if state == "ok" else None,
            )
        )
    selected = [p for p in profiles if selection in ("all", p["id"])]
    rates = [p["rate"] for p in selected if p["rate"] is not None]
    online = sum(n["online"] for n in nodes.values())
    measured = sum(p["state"] == "ok" for p in profiles)
    health = dict(
        online=online,
        count=len(nodes),
        issues=[n["name"] + " · " + n["issue"] for n in nodes.values() if n["issue"]],
        success=max((n["time"] or 0 for n in nodes.values()), default=0) or None,
        collection="ok"
        if online == len(nodes) and measured == len(rows)
        else "partial"
        if online
        else "down",
        ssh="ok" if online else "down",
    )
    return dict(
        period=period,
        selection=selection,
        now=now,
        profiles=profiles,
        services=[],
        health=health,
        interval=10,
        chart=chart,
        step=step,
        start=start,
        rate=sum(rates) if rates else None,
        total=sum(sum(p) for p in chart if p) if any(chart) else None,
    )


def comparison(db, nodes, period, now):
    today = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        today -= timedelta(days=today.weekday())
    shift = (7 if period == "week" else 1) * 86400
    where = scope(nodes)

    def window(start, end):
        rows = {}
        for key, down, up in db.execute(
            "SELECT id,sum(down),sum(up) FROM samples WHERE "
            + where
            + " AND time>=? AND time<? GROUP BY id",
            (*nodes, start, end),
        ):
            rows[key] = dict(down=down, up=up)
        slots = db.execute(
            "SELECT count(*) FROM (SELECT DISTINCT sid,time/300 FROM samples WHERE "
            + where
            + " AND time>=? AND time<?)",
            (*nodes, start, end),
        ).fetchone()[0]
        return dict(
            start=start,
            end=end,
            measured=bool(rows),
            rows=rows,
            complete=bool(rows) and slots == len(nodes) * ((end - 1) // 300 - start // 300 + 1),
            down=sum(r["down"] for r in rows.values()) if rows else None,
            up=sum(r["up"] for r in rows.values()) if rows else None,
        )

    names = {
        r["id"]: nodes[r["sid"]]["name"] + " · " + (r["name"] or r["original"])
        for r in db.execute("SELECT * FROM profiles WHERE " + where, tuple(nodes))
    }
    start = int(today.timestamp())
    return dict(names=names, current=window(start, now), previous=window(start - shift, now - shift))


def events(db, nodes, category, before):
    where = scope(nodes)
    params = [int(before or 2**62), *nodes]
    if category != "all":
        where += " AND category=?"
        params.append(category)
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM events WHERE id<? AND " + where + " ORDER BY id DESC LIMIT 41", params
        )
    ]
    for r in rows:
        r["subject"] = " · ".join(filter(None, [nodes[r["sid"]]["name"], r["subject"]]))
    return dict(events=rows[:40], next=rows[39]["id"] if len(rows) > 40 else None)
