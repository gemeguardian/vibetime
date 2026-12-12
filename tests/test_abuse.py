"""Anti-abuse: the ingest window, per-account budgets and soft flags -- and that real use passes clean."""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from vibetime.abuse import IngestLimiter, flag_days, public_flags
from vibetime.api import create_app
from vibetime.config import Config
from vibetime.db import Database
from vibetime.events import EventIngestor
from vibetime.stats import StatsEngine
from vibetime.timeutil import TimeRange, get_tz

TZ = get_tz("Europe/Moscow")
DAY = date(2026, 10, 1)
MIN = 60_000
H = 60 * MIN


def at(h: float, d: date = DAY) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp() * 1000 + h * H)


class Clock:
    def __init__(self, t: int):
        self.t = t

    def __call__(self) -> int:
        return self.t


def make(tmp_path, **kw):
    cfg = Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist", **kw)
    db = Database(cfg.database)
    eng = StatsEngine(cfg, db)
    ing = EventIngestor(cfg, db, on_change=eng.invalidate)
    clock = Clock(at(23.9))
    eng.clock = ing.clock = clock
    return cfg, eng, ing, clock


n = 0


def ev(ts, type_="tool", session="s", agent="claude-code", **kw):
    global n
    n += 1
    return {"id": f"e{n}", "ts": ts, "type": type_, "agent": agent, "session": session, "cwd": "/opt/A", **kw}


def human(session: str, start: int, hours: float, rnd: random.Random) -> list[dict]:
    """A real-looking turn stream: prompts, bursts of tool calls with files, tokens, irregular gaps."""
    out, t, end = [], start, start + int(hours * H)
    while t < end:
        out.append(ev(t, "prompt", session))
        for _ in range(rnd.randint(3, 25)):
            t += int(rnd.choice((rnd.uniform(1, 15), rnd.uniform(15, 90), rnd.uniform(90, 280))) * 1000)
            out.append(ev(t, "tool", session, tool="Edit", is_write=True,
                          files=[{"path": "/opt/A/main.py", "project": "/opt/A"}]))
        t += rnd.randint(5, 60) * 1000
        out.append(ev(t, "turn_end", session, tokens={"input": 1200, "output": 300}))
        t += rnd.randint(1, 4) * 1000
    return out


# ------------------------------------------------------------------ window
def test_old_events_are_skipped(tmp_path):
    cfg, eng, ing, clock = make(tmp_path)
    now = clock.t
    r = ing.ingest([ev(now - 31 * 24 * H), ev(now - 40 * 24 * H, session="x"), ev(now - 29 * 24 * H), ev(now - MIN)])
    assert r["accepted"] == 2 and r["skipped"] == 2 and r["too_old"] == 2
    cfg2, eng2, ing2, clock2 = make(tmp_path / "off", max_event_age_days=0)
    r = ing2.ingest([ev(clock2.t - 300 * 24 * H)])
    assert r["accepted"] == 1 and r["too_old"] == 0


# ------------------------------------------------------------------ budgets
def test_limiter_budgets(tmp_path):
    cfg = Config(ingest_requests_per_minute=3, ingest_events_per_hour=100, ingest_events_per_day=150)
    lim = IngestLimiter(cfg)
    t = [1_000_000.0]
    lim.clock = lambda: t[0]
    assert [lim.check(1, 10) for _ in range(3)] == [None, None, None]
    wait = lim.check(1, 10)
    assert wait and 0 < wait <= 60
    assert lim.check(1, 0, dry=True) and lim.check(2, 10) is None   # other accounts are not affected
    t[0] += wait
    assert lim.check(1, 10) is None                               # the minute slid out: 40 events so far
    t[0] += 61
    assert lim.check(1, 70) is not None                           # 110 > 100 an hour
    assert lim.check(1, 60) is None
    t[0] += 3600
    assert lim.check(1, 60) is not None                           # 160 > 150 a day
    w = lim.check(1, 40)
    assert w is None
    # a batch bigger than a budget still gets through an empty window (never stuck in the queue)
    assert lim.check(3, 1000) is None and 3000 <= lim.check(3, 1) <= 3600
    # dry checks count nothing
    assert lim.check(4, 0, dry=True) is None and 4 not in lim.buckets


def test_api_429_keeps_events_queued(tmp_path):
    cfg = Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist",
                 ingest_requests_per_minute=2)
    client = TestClient(create_app(cfg))
    h = {"Authorization": "Bearer k"}
    import time
    now = int(time.time() * 1000)
    for i in range(2):
        assert client.post("/api/v1/events", headers=h, json={"events": [ev(now - i * 1000)]}).status_code == 200
    r = client.post("/api/v1/events", headers=h, json={"events": [ev(now)]})
    # the client parks a batch only on 400 / 413 / 422; anything else keeps it queued for a resend
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0 and "nothing is lost" in r.text


# ------------------------------------------------------------------ flags
def test_real_use_is_not_flagged(tmp_path):
    cfg, eng, ing, clock = make(tmp_path)
    rnd = random.Random(7)
    ing.ingest(human("a", at(9), 5, rnd) + human("b", at(10.5), 3, rnd) + human("c", at(15), 6, rnd))
    assert eng.aggregate(TimeRange("custom", DAY, DAY, TZ)).days[DAY] >= 9 * H   # long, busy, parallel
    assert flag_days(eng, TZ, DAY, DAY) == {}


def test_script_patterns_are_flagged(tmp_path):
    cfg, eng, ing, clock = make(tmp_path)
    rnd = random.Random(3)
    # a cron job: one tool call every 4 minutes, 3 hours
    ing.ingest([ev(at(1) + i * 4 * MIN, session="cron", tool="Bash") for i in range(46)])
    # one "turn end" with a 30-minute duration every 30 minutes: 4 hours from 8 events
    ing.ingest([ev(at(6) + i * 30 * MIN, "turn_end", session="fill", duration_ms=30 * MIN) for i in range(1, 9)])
    # "model steps" at random intervals, but no tool call, token, file or edit ever
    t, evs = at(12), []
    while t < at(14):
        t += rnd.randint(20, 200) * 1000
        evs.append(ev(t, "usage", session="hollow"))
    ing.ingest(evs)
    # and a real session the same day stays clean
    ing.ingest(human("real", at(15), 3, rnd))
    flags = flag_days(eng, TZ, DAY, DAY)[DAY]
    got = {f["session"].split(":", 1)[1]: f["reason"] for f in flags}
    assert got == {"cron": "robotic", "fill": "sparse", "hollow": "empty"}, flags
    assert next(f for f in flags if f["reason"] == "robotic")["every_s"] == 240
    assert public_flags({DAY: flags}) == [{"date": "2026-10-01", "reasons": ["robotic", "sparse", "empty"]}]


def test_marathon_needs_several_days_in_a_row(tmp_path):
    cfg, eng, ing, clock = make(tmp_path)
    rnd = random.Random(11)
    days = [DAY + timedelta(days=i) for i in range(5)]
    for d in days[:3] + days[4:]:   # three long days in a row, a gap, one more long day
        evs = []
        for k in range(3):
            evs += human(f"{d}-{k}", at(6 + k * 6, d), 5.9, rnd)
        clock.t = at(23.99, d)
        ing.ingest(evs)
    clock.t = at(23.9, days[-1])
    flags = flag_days(eng, TZ, days[0], days[-1])
    assert sorted(flags) == days[:3]
    assert all(f["reason"] == "marathon" and f["hours"] >= 16 and f["days_in_row"] == 3
               for d in days[:3] for f in flags[d])
