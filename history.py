"""Profile counters and history. All keys are scoped to a server."""

from datetime import datetime, timedelta, timezone

MAX_INTERVAL = 45

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (sid TEXT PRIMARY KEY, config TEXT, updated INTEGER, issue TEXT, load TEXT);
CREATE TABLE IF NOT EXISTS profiles (
    sid TEXT, id TEXT PRIMARY KEY, original TEXT, name TEXT, route TEXT, transport TEXT,
    state TEXT, seen INTEGER, measured INTEGER, generation TEXT, down INTEGER, up INTEGER,
    rate REAL, present INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS by_node ON profiles(sid,present);
CREATE TABLE IF NOT EXISTS profile_rates (id TEXT PRIMARY KEY, down REAL, up REAL);
CREATE TABLE IF NOT EXISTS samples (
    sid TEXT, id TEXT, time INTEGER, down INTEGER, up INTEGER, PRIMARY KEY(id,time)
);
CREATE INDEX IF NOT EXISTS by_time ON samples(sid,time);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, sid TEXT, time INTEGER, category TEXT, code TEXT, subject TEXT, outcome TEXT
);
CREATE TABLE IF NOT EXISTS pending (sid TEXT, token TEXT, name TEXT, route TEXT, PRIMARY KEY(sid,token));
"""


def _remote_interval(previous, current):
    """Use seconds between captures on the VPS, independent of SSH round trips."""
    if not previous or not current:
        return None
    if current.get("boot_id") != previous.get("boot_id"):
        return 0
    if "monotonic" not in current or "monotonic" not in previous:
        return None
    return current["monotonic"] - previous["monotonic"]


def record(db, sid, data, now, previous_raw=None):
    interval = _remote_interval(previous_raw, data.get("raw"))
    # Keep retired profiles for reports, but never carry their counters across a gap.
    old = {r["id"]: r for r in db.execute("SELECT * FROM profiles WHERE sid=? AND present=1", (sid,))}
    for row in data["profiles"]:
        key = sid + "." + row["key"]
        last = old.pop(key, None)
        state = row["state"]
        counters = row.get("down"), row.get("up")
        if state == "ok" and not all(type(v) is int and 0 <= v < 2**63 for v in counters):
            state = "unavailable"
        if state != "ok":
            counters = None, None
        rate = rate_down = rate_up = seen = None
        if (
            state == "ok"
            and last
            and last["state"] == "ok"
            and last["down"] is not None
            and last["up"] is not None
            and last["measured"] is not None
            and last["generation"] == data["generation"]
        ):
            age = now - last["measured"]
            seconds = age if interval is None else interval
            down, up = counters[0] - last["down"], counters[1] - last["up"]
            if interval is None and age == 0 and min(down, up) >= 0:
                # A manual refresh can hit the same second as a scheduled poll.
                # Preserve the baseline so that the next delta includes these bytes.
                continue
            if 0 <= age <= MAX_INTERVAL and 0 < seconds <= MAX_INTERVAL and min(down, up) >= 0:
                minute = now // 60 * 60
                db.execute(
                    """INSERT INTO samples VALUES(?,?,?,?,?)
                    ON CONFLICT(id,time) DO UPDATE SET down=down+excluded.down,up=up+excluded.up""",
                    (sid, key, minute, down, up),
                )
                rate_down, rate_up = down / seconds, up / seconds
                rate = (down + up) / seconds
                if down + up:
                    seen = now
        db.execute("INSERT OR REPLACE INTO profile_rates VALUES(?,?,?)", (key, rate_down, rate_up))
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
                state,
                seen,
                now,
                data["generation"],
                *counters,
                rate,
            ),
        )

    db.executemany("UPDATE profiles SET present=0 WHERE id=?", ((key,) for key in old))


def scope(nodes):
    return "sid IN (" + ",".join("?" for _ in nodes) + ")"


def dashboard(db, nodes, period, selection, now):
    count, step = {"hour": (60, 60), "day": (96, 900), "week": (168, 3600)}[period]
    start = now // 60 * 60 - count * step + 60
    where = scope(nodes)
    rows = db.execute(
        """SELECT p.*,r.down AS rate_down,r.up AS rate_up
           FROM profiles AS p LEFT JOIN profile_rates AS r ON r.id=p.id WHERE present=1 AND """
        + where
        + " ORDER BY sid,p.rowid",
        tuple(nodes),
    ).fetchall()
    if not any(r["id"] == selection for r in rows):
        selection = "all"
    chart = [None] * count
    totals = {}
    summaries = {
        sid: dict(id=sid, name=node["name"], total=None, rate=None, recent=0, count=0, measured=0)
        for sid, node in nodes.items()
    }
    for sid, key, bucket, down, up in db.execute(
        """
        SELECT sid,id,(time-?)/? AS bucket,sum(down),sum(up) FROM samples WHERE time>=? AND time<=? AND
        """
        + where
        + " GROUP BY id,bucket",
        (start, step, start, now, *nodes),
    ):
        # A retired profile's historical usage still contributes to its server.
        summary = summaries[sid]
        summary["total"] = (summary["total"] or 0) + down + up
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
        if state == "ok" and (r["measured"] is None or not 0 <= now - r["measured"] <= MAX_INTERVAL):
            state = "unavailable"
        recent = state == "ok" and r["seen"] is not None and 0 <= now - r["seen"] <= 60
        summary = summaries[r["sid"]]
        summary["count"] += 1
        summary["recent"] += int(recent)
        if state == "ok":
            summary["measured"] += 1
            if r["rate"] is not None:
                summary["rate"] = (summary["rate"] or 0) + r["rate"]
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
                recent=recent,
                down=down,
                up=up,
                rate=r["rate"] if state == "ok" else None,
                rate_down=r["rate_down"] if state == "ok" else None,
                rate_up=r["rate_up"] if state == "ok" else None,
            )
        )
    selected = [p for p in profiles if selection in ("all", p["id"])]
    rates = [p for p in selected if p["rate"] is not None]

    def speed(field):
        # During upgrade the combined rate may still be cached without a split.
        if rates and all(p[field] is not None for p in rates):
            return sum(p[field] for p in rates)
        return None

    online = sum(n["online"] for n in nodes.values())
    measured = sum(p["state"] == "ok" for p in profiles)
    if not nodes or not online and all(not n["time"] and not n["issue"] for n in nodes.values()):
        collection = "waiting"
    elif not online:
        collection = "down"
    elif (
        online < len(nodes)
        or measured < sum(p["state"] != "paused" for p in profiles)
        or any(n["issue"] for n in nodes.values())
    ):
        collection = "partial"
    else:
        collection = "ok"
    health = dict(
        online=online,
        count=len(nodes),
        issues=[n["name"] + " · " + n["issue"] for n in nodes.values() if n["issue"]],
        success=max((n["time"] or 0 for n in nodes.values()), default=0) or None,
        collection=collection,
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
        by_server=list(summaries.values()),
        rate=speed("rate"),
        rate_down=speed("rate_down"),
        rate_up=speed("rate_up"),
        total=sum(sum(p) for p in chart if p) if any(chart) else None,
    )


def comparison(db, nodes, period, now):
    if period not in ("day", "week"):
        raise ValueError(period)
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
            "SELECT count(*) FROM (SELECT DISTINCT sid,time/60 FROM samples WHERE "
            + where
            + " AND time>=? AND time<?)",
            (*nodes, start, end),
        ).fetchone()[0]
        return dict(
            start=start,
            end=end,
            measured=bool(rows),
            rows=rows,
            complete=bool(rows) and slots == len(nodes) * ((end - 1) // 60 - start // 60 + 1),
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
