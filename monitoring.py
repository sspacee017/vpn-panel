"""One-minute host peaks and threshold transitions, independent of Xray counters."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS host_minutes (
    sid TEXT, time INTEGER, cpu REAL, memory REAL, disk REAL, down REAL, up REAL,
    PRIMARY KEY (sid,time)
);
CREATE TABLE IF NOT EXISTS alerts (
    sid TEXT, resource TEXT, started INTEGER, PRIMARY KEY (sid,resource)
);
"""

RESOURCES = {"cpu": "Процессор", "memory": "Память", "disk": "Диск"}


def record(db, sid, load, now, log):
    net = load["network"] or {}
    minute = now // 60 * 60
    values = [load[k]["percent"] for k in RESOURCES] + [net.get("down"), net.get("up")]
    previous = db.execute(
        "SELECT cpu,memory,disk,down,up FROM host_minutes WHERE sid=? AND time=?", (sid, minute)
    ).fetchone()
    if previous:
        values = [
            max((v for v in pair if v is not None), default=None) for pair in zip(values, previous)
        ]
    db.execute("INSERT OR REPLACE INTO host_minutes VALUES(?,?,?,?,?,?,?)", (sid, minute, *values))
    for key, label in RESOURCES.items():
        value = load[key]["percent"]
        if value is None:
            continue
        if value >= 85:
            if db.execute("INSERT OR IGNORE INTO alerts VALUES(?,?,?)", (sid, key, now)).rowcount:
                log(db, sid, "service", "limit_high", f"{label} · {value:g} %", "warning")
        elif value < 80:
            if db.execute("DELETE FROM alerts WHERE sid=? AND resource=?", (sid, key)).rowcount:
                log(db, sid, "service", "limit_clear", f"{label} · {value:g} %", "ok")


def series(db, sid, now):
    start = now // 60 * 60 - 59 * 60
    rows = db.execute(
        "SELECT * FROM host_minutes WHERE sid=? AND time BETWEEN ? AND ? ORDER BY time",
        (sid, start, now),
    )
    return {"start": start, "points": [dict(r) for r in rows]}


def warnings(db, sid):
    return [
        RESOURCES[r[0]]
        for r in db.execute("SELECT resource FROM alerts WHERE sid=? ORDER BY started", (sid,))
    ]
