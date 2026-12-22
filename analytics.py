"""Cross-server host peaks and an advisory monthly budget for recorded Xray traffic."""

import calendar
from datetime import datetime, timezone

from connections import Problem

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_traffic (
    sid TEXT, day INTEGER, volume INTEGER, minutes INTEGER, PRIMARY KEY (sid,day)
);
CREATE TABLE IF NOT EXISTS traffic_budgets (
    sid TEXT PRIMARY KEY, gib INTEGER NOT NULL
);
"""

DAY = 86400
WINDOWS = {"hour": (60, 60), "day": (96, 900), "week": (168, 3600), "month": (120, 21600)}
METRICS = {"cpu", "memory", "disk", "down", "up"}


def detach(db, sid):
    db.execute("DELETE FROM daily_traffic WHERE sid=?", (sid,))
    db.execute("DELETE FROM traffic_budgets WHERE sid=?", (sid,))


def _totals(db, sid, start, end):
    return db.execute(
        """SELECT time / 86400 * 86400 AS day, sum(down+up), count(DISTINCT time)
           FROM samples WHERE sid=? AND time>=? AND time<? GROUP BY day""",
        (sid, start, end),
    )


def _since(db, sid, start):
    last = db.execute("SELECT max(day) FROM daily_traffic WHERE sid=?", (sid,)).fetchone()[0]
    return start if last is None else max(start, last + DAY)


def archive(db, now):
    """Keep finalized per-day totals after the 15-day raw data window rolls off."""
    today = now // DAY * DAY
    start = today - 32 * DAY
    db.execute("DELETE FROM daily_traffic WHERE day<?", (start,))
    for (sid,) in db.execute("SELECT sid FROM nodes"):
        since = _since(db, sid, start)
        if since < today:
            db.executemany(
                "INSERT INTO daily_traffic VALUES(?,?,?,?)",
                [(sid, *row) for row in _totals(db, sid, since, today)],
            )


def _forecast(db, sid, now):
    stamp = datetime.fromtimestamp(now, timezone.utc)
    today = now // DAY * DAY
    first = today - (stamp.day - 1) * DAY
    end = first + calendar.monthrange(stamp.year, stamp.month)[1] * DAY
    week = today - 7 * DAY
    start = min(first, week)
    # Omit the current minute, which may contain a single poll.
    stop = now // 60 * 60
    daily = list(
        db.execute(
            "SELECT day,volume,minutes FROM daily_traffic WHERE sid=? AND day>=? AND day<?",
            (sid, start, today),
        )
    )
    daily.extend(_totals(db, sid, _since(db, sid, start), stop))
    days = [row[1] for row in daily if week <= row[0] < today and row[2] >= 1296]
    month = [row for row in daily if row[0] >= first]
    observed = sum(row[1] for row in month) if month else None
    minutes = sum(row[2] for row in month)
    budget = db.execute("SELECT gib FROM traffic_budgets WHERE sid=?", (sid,)).fetchone()
    gib = budget[0] if budget else None
    projected = daily_rate = exhaust = None
    if len(days) >= 3:
        daily_rate = round(sum(days) / len(days))
        if observed is not None or stop == first:
            projected = (observed or 0) + round(daily_rate * (end - stop) / DAY)
            if gib and daily_rate > 0 and (observed or 0) < gib * 2**30 <= projected:
                exhaust = stop + round((gib * 2**30 - (observed or 0)) * DAY / daily_rate)
    return dict(
        first=first,
        end=end,
        gib=gib,
        observed=observed,
        minutes=minutes,
        elapsed=(stop - first) // 60,
        days=len(days),
        daily_rate=daily_rate,
        projected=projected,
        exhaust=exhaust,
    )


def read(db, nodes, q, now):
    period = q.get("period", "day")
    metric = q.get("metric", "cpu")
    if period not in WINDOWS or metric not in METRICS:
        raise Problem("invalid")
    count, step = WINDOWS[period]
    start = now // step * step - (count - 1) * step
    result = []
    for sid, node in nodes.items():
        # The column name is selected only from the fixed METRICS allowlist.
        rows = db.execute(
            f"""SELECT (time-?)/? AS slot, max({metric}), count({metric})
                FROM host_minutes WHERE sid=? AND time>=? AND time<=? GROUP BY slot""",
            (start, step, sid, start, now),
        )
        values, minutes = [None] * count, [0] * count
        for index, value, coverage in rows:
            values[index] = value
            minutes[index] = coverage
        result.append(
            dict(
                id=sid,
                name=node["name"],
                online=node["online"],
                issue=node["issue"],
                values=values,
                minutes=minutes,
                forecast=_forecast(db, sid, now),
            )
        )
    return dict(start=start, step=step, count=count, metric=metric, now=now, servers=result)


def write(db, nodes, body, now):
    if len(nodes) != 1 or body.get("operation") != "budget" or "gib" not in body:
        raise Problem("invalid")
    sid, node = next(iter(nodes.items()))
    if body.get("revision") != node.get("revision"):
        raise Problem("conflict")
    gib = body["gib"]
    if gib is None:
        db.execute("DELETE FROM traffic_budgets WHERE sid=?", (sid,))
    elif type(gib) is int and 1 <= gib <= 1_000_000:
        db.execute("INSERT OR REPLACE INTO traffic_budgets VALUES(?,?)", (sid, gib))
    else:
        raise Problem("invalid")
    return dict(id=sid, forecast=_forecast(db, sid, now))
