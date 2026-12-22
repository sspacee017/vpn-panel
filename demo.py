"""Local, synthetic fixtures. Never send these hosts to SSH."""

import json
import math
import random
import secrets
from datetime import datetime, timezone

import connections
import subscriptions


def seed(db, now):
    rng = random.Random(38)
    for i, (name, provider, host) in enumerate(
        [
            ("Амстердам", "North Hosting", "nl"),
            ("Франкфурт", "West Cloud", "de"),
            ("Хельсинки", "North Hosting", "fi"),
        ]
    ):
        sid = host
        s = dict(
            id=sid,
            name=name,
            provider=provider,
            host=host + ".example.org",
            port=22,
            user="admin",
            unit="xray.service",
            config="/usr/local/etc/xray/config.json",
            binary="/usr/local/bin/xray",
            identity="",
            tag="",
            routes="Основной | vless://{id}@" + host + ".example.org:443?security=tls&type=tcp",
        )

        def space(total, pct):
            size = total * 1024**3
            used = int(size * pct / 100)
            return dict(
                total=size, used=used, available=size - used, percent=pct, swap_total=0, swap_used=0
            )

        load = dict(
            cpu=dict(
                percent=[26, 48, 13][i], cores=[4, 8, 2][i], steal_percent=0.1, load=[0.65, 0.71, 0.83]
            ),
            memory=space(4, [41, 58, 32][i]),
            disk=space(80, [28, 39, 19][i]),
            uptime=893211,
            network=dict(
                name="eth0", down=[5120000, 8124000, 1724000][i], up=[982000, 1320000, 250000][i]
            ),
            time=now,
        )
        db.execute(
            "INSERT INTO nodes VALUES(?,?,?,?,?)", (sid, json.dumps(s), now, None, json.dumps(load))
        )
        db.execute(
            "INSERT INTO events(sid,time,category,code) VALUES(?,?,?,?)",
            (sid, now - 90 + i, "service", "collection_ready"),
        )
        for j, label in enumerate(
            [["Анна", "Рабочий Mac", "Планшет"], ["Илья", "Анна", "Телефон"], ["Ноутбук", "Мария"]][i]
        ):
            key = sid + "." + str(j)
            active = j == 0 or (i == 1 and j == 1)
            db.execute(
                """INSERT INTO profiles(sid,id,original,transport,state,seen,measured,rate)
                         VALUES(?,?,?,?,?,?,?,?)""",
                (
                    sid,
                    key,
                    label,
                    "TLS · TCP",
                    "ok",
                    now - (9 if active else 7500),
                    now,
                    rng.randint(200000, 4200000) if active else 0,
                ),
            )
            db.execute(
                "INSERT INTO profile_rates SELECT id,rate*0.85,rate*0.15 FROM profiles WHERE id=?",
                (key,),
            )
            samples = []
            for t in range(now // 60 * 60 - 14 * 86400, now + 1, 60):
                if not active and now - t < 7500:
                    continue
                x = (now - t) / 900
                wave = (
                    0.65
                    + 0.43 * math.cos(x * 0.17 + i)
                    + 0.22 * math.sin(x * 0.49)
                    + 0.11 * math.sin(x * 1.17)
                )
                volume = int(max(0.02, wave) * rng.random() * 4000000 * (3 - j))
                samples.append((sid, key, t, volume, int(volume * rng.uniform(0.06, 0.32))))
            db.executemany("INSERT INTO samples VALUES(?,?,?,?,?)", samples)

        db.execute("INSERT INTO traffic_budgets VALUES(?,?)", (sid, [330, 530, 250][i]))
        for minute in range(7 * 1440):
            if sid == "fi" and 1520 < minute < 1650:
                continue
            factor = 1 + 0.38 * math.sin(minute * 0.21 + i) + 0.13 * math.cos(minute * 0.83)
            db.execute(
                "INSERT INTO host_minutes VALUES(?,?,?,?,?,?,?)",
                (
                    sid,
                    (now // 60 - minute) * 60,
                    round(
                        min(
                            99, load["cpu"]["percent"] * factor * (1 + 0.22 * math.sin(minute / 235 + i))
                        ),
                        1,
                    ),
                    round(load["memory"]["percent"] + 3 * math.sin(minute * 0.17), 1),
                    load["disk"]["percent"],
                    int(load["network"]["down"] * factor),
                    int(load["network"]["up"] * factor),
                ),
            )

    month = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")
    for key, group, limit, used, days in (
        ("nl.0", "Семья", 100, 38, 5),
        ("de.1", "Семья", 50, 19, 5),
        ("fi.0", "Работа", 200, 110, 28),
    ):
        db.execute(
            """INSERT INTO profile_access(id,label,quota,used,expires,monthly,month)
                       VALUES(?,?,?,?,?,1,?)""",
            (key, group, limit * 2**30, used * 2**30, now + days * 86400, month),
        )
    db.execute(
        "INSERT INTO subscriptions VALUES(?,?,?,?,?,1)",
        ("anna", "Анна", secrets.token_urlsafe(32), 3, secrets.token_hex(10)),
    )
    for sid, profile, label in (("nl", "nl.0", "🇳🇱 Нидерланды"), ("de", "de.1", "🇩🇪 Германия")):
        settings = json.loads(db.execute("SELECT config FROM nodes WHERE sid=?", (sid,)).fetchone()[0])
        route = next(iter(connections.routes(settings)))
        db.execute("INSERT INTO destinations VALUES(?,?,?,?,?)", ("anna", sid, profile, route, label))
    row = db.execute("SELECT * FROM subscriptions WHERE id='anna'").fetchone()
    for name, age in (("Телефон", 83), ("Ноутбук", 1350)):
        subscriptions.register(db, row, secrets.token_hex(12), now - age)
        db.execute("UPDATE devices SET label=? WHERE sub='anna' AND last_seen=?", (name, now - age))
