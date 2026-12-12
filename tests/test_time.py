"""How the time counter behaves: only the time the AI works counts, and predictably.

The rules (see stats.py): a pause between two events of a session counts fully when the AI was
busy during it -- it opens with your prompt or with work and closes with work or the turn end -- and
it is not longer than `timeout` minutes inside a turn (`ai_gap` in a stream of tool calls without
prompts and turn ends). Nothing else counts: an agent that is merely open, you reading the answer
and typing the next prompt, breaks. So the counter
  * stands still while the agent waits for you and runs while the AI works -- exactly with the wall
    clock, also between events (no lag, no lumps: the next event never makes it jump),
  * drops an open pause that turns out not to be AI work (nothing came in time, or your next prompt
    came first) and then stays put,
  * never counts a minute twice when several agents work at once,
  * gives the same numbers whatever the order / batching of delivery,
  * agrees between all endpoints and between warm caches and a cold engine.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from vibetime.api import create_app
from vibetime.config import Config
from vibetime.db import Database
from vibetime.events import EventIngestor
from vibetime.stats import StatsEngine, _union
from vibetime.timeutil import TimeRange, get_tz, resolve_range

TZ = get_tz("Europe/Moscow")
DAY = date(2026, 10, 1)
NEXT = DAY + timedelta(days=1)
MIN = 60_000
T = Config().timeout_minutes  # the longest pause inside a turn that still counts, minutes
G = Config().ai_gap_minutes   # the same between tool calls reported without turns, minutes


def at(h: int, m: float = 0, d: date = DAY) -> int:
    return int(datetime(d.year, d.month, d.day, h, 0, tzinfo=TZ).timestamp() * 1000 + m * MIN)


class Clock:
    def __init__(self, t: int):
        self.t = t

    def __call__(self) -> int:
        return self.t


_n = 0


def ev(ts, type_="tool", agent="opencode", session="a", **kw):
    global _n
    _n += 1
    return {"id": kw.pop("id", f"t{_n}"), "ts": ts, "type": type_, "agent": agent, "session": session, **kw}


def make(tmp_path, name="vt"):
    cfg = Config(database=tmp_path / f"{name}.db", api_key="k", dist_dir=tmp_path / "dist")
    db = Database(cfg.database)
    clock = Clock(at(9))
    eng = StatsEngine(cfg, db)
    ing = EventIngestor(cfg, db, on_change=eng.invalidate)
    eng.clock = ing.clock = clock
    return cfg, db, ing, eng, clock


@pytest.fixture
def live(tmp_path):
    return make(tmp_path)


def summary(eng, d: date = DAY, **filters) -> dict:
    return eng.summary(TimeRange("day", d, d, TZ), **filters)


def total(eng, d: date = DAY) -> float:
    return summary(eng, d)["total_seconds"]


def test_first_activity_is_lazy():
    calls = []

    def first():
        calls.append(True)
        return DAY

    assert resolve_range("last_7_days", TZ, first_activity=first).days == 7
    assert resolve_range(None, TZ, DAY.isoformat(), NEXT.isoformat(), first).start == DAY
    assert not calls
    assert resolve_range("all time", TZ, first_activity=first).start == DAY
    assert resolve_range(None, TZ, end=NEXT.isoformat(), first_activity=first).start == DAY
    assert len(calls) == 2


def test_union_matches_latest_start_at_every_instant():
    # Include ties and nested overlaps where an older agent should resume.
    rnd = random.Random(2026)
    for _ in range(40):
        pauses = [(start, start + rnd.randrange(1, 12), sid, sid)
                  for sid, start in enumerate(rnd.choices(range(25), k=20))]
        pieces = _union(pauses.copy())
        assert all(start < end for start, end, _ in pieces)
        assert all(a[1] <= b[0] for a, b in zip(pieces, pieces[1:]))
        for t in range(36):
            active = [(start, sid) for start, end, sid, _ in pauses if start <= t < end]
            expected = max(active)[1] if active else None
            assert next((sid for start, end, sid in pieces if start <= t < end), None) == expected


def test_live_lookup_batches_closed_sessions_and_skips_history(live):
    _, db, ing, eng, clock = live
    clock.t = at(10, 3)
    batch = [ev(at(10, minute), kind, session=str(i)) for i in range(24)
             for minute, kind in [(0, "prompt"), (1, "turn_end")]]
    ing.ingest([*batch, ev(at(10, 2), "prompt", session="running")])
    tr = TimeRange("day", DAY, DAY, TZ)
    eng.aggregate(tr)  # warm the cache, then advance the clock to force a fresh live lookup
    clock.t += 1000
    queries = []
    with db.use() as conn:
        conn.set_trace_callback(queries.append)
        try:
            assert eng.aggregate(tr).total == 2 * MIN + 1000
            assert len([q for q in queries if "heartbeats" in q]) == 1
            queries.clear()
            clock.t = at(1, d=NEXT)
            assert eng.aggregate(tr).total == MIN
            assert not any("heartbeats" in q for q in queries)
        finally:
            conn.set_trace_callback(None)


def test_combined_filters_preserve_ids_and_aliases(live):
    _, _, ing, eng, clock = live
    clock.t = at(10, 4)
    ing.ingest([ev(at(10), "prompt", model="gemini-3.8-flash-high", project="/Dev/Demo",
                   machine="Laptop", files=["/Dev/Demo/x.py"]), ev(at(10, 2), "turn_end")])
    filters = dict(agent="opencode,other", model="GEMINI-3.8-FLASH", machine="PC,laptop", language="PYTHON")
    assert summary(eng, project="demo", **filters)["total_seconds"] == 120
    assert summary(eng, project="/Dev/Demo", **filters)["total_seconds"] == 120
    assert summary(eng, project="/dev/demo", **filters)["total_seconds"] == 0
    assert summary(eng, agent="OpenCode")["total_seconds"] == 0


# ----------------------------------------------------------------- what counts
def test_an_open_agent_counts_nothing(live):
    """Claude Code opened, nothing sent, closed: no time at all."""
    cfg, db, ing, eng, clock = live
    cc = dict(agent="claude-code", session="cc")
    clock.t = at(10)
    ing.ingest([ev(at(10), "session_start", **cc)])
    for m in (0, 1, 5, 20):
        clock.t = at(10, m)
        s = summary(eng)
        assert s["total_seconds"] == 0 and s["live_from_ms"] is None
    clock.t = at(10, 21)
    ing.ingest([ev(at(10, 20), "activity", **cc), ev(at(10, 21), "session_end", **cc)])
    clock.t = at(11)
    assert total(eng) == 0


def test_only_the_ai_turns_count(live):
    """Reading the answer and typing the next prompt is your time, not the AI's."""
    cfg, db, ing, eng, clock = live
    cc = dict(agent="claude-code", session="cc")
    clock.t = at(10, 8)
    ing.ingest([ev(at(10), "session_start", **cc), ev(at(10, 3), "prompt", **cc), ev(at(10, 4), **cc),
                ev(at(10, 6), **cc), ev(at(10, 8), "turn_end", duration_ms=5 * MIN, **cc)])
    for m in (8, 10, 13):   # the answer is there: the counter waits for you
        clock.t = at(10, m)
        s = summary(eng)
        assert s["total_seconds"] == 5 * 60 and s["live_from_ms"] is None
    clock.t = at(10, 30)
    ing.ingest([ev(at(10, 14), "prompt", **cc), ev(at(10, 16), "turn_end", duration_ms=2 * MIN, **cc),
                ev(at(10, 30), "session_end", **cc)])
    clock.t = at(11)
    s = summary(eng)
    assert s["total_seconds"] == (5 + 2) * 60   # 10:03-10:08 and 10:14-10:16
    assert {x["name"] for x in s["activity"]} <= {"generating", "tools"}


def test_the_counter_runs_during_a_turn_and_stops_at_its_end(live):
    cfg, db, ing, eng, clock = live
    clock.t = at(10)
    ing.ingest([ev(at(10), "prompt")])
    for sec in (0, 30, 60, 200, 320):   # a silent turn: the AI thinks / writes
        clock.t = at(10) + sec * 1000
        assert total(eng) == sec
    s = summary(eng)
    assert (s["live_from_ms"], s["live_until_ms"]) == (at(10), at(10, T))
    ing.ingest([ev(clock.t, "turn_end", duration_ms=320_000)])   # the answer
    s = summary(eng)
    assert s["total_seconds"] == 320 and s["live_from_ms"] is None
    clock.t = at(10, 30)
    assert total(eng) == 320


def test_a_tool_stream_ticks_with_the_wall_clock(live):
    """Tool calls without prompts (a chat app over MCP): the counter grows exactly as real time does."""
    cfg, db, ing, eng, clock = live
    t0 = at(10)
    for k in range(41):  # a tool call every 30 s for 20 minutes
        clock.t = t0 + k * 30_000
        ing.ingest([ev(clock.t, agent="le-chat", session="n")])
        for dt in (0, 10_000, 20_000):  # the dashboard polls in between
            clock.t = t0 + k * 30_000 + dt
            assert total(eng) == (clock.t - t0) / 1000


@pytest.mark.parametrize("gap", [1, 5, T - 1, T, T + 1, 20, 90])
def test_a_pause_in_a_turn_counts_fully_up_to_the_timeout(live, gap):
    cfg, db, ing, eng, clock = live
    clock.t = at(13)
    ing.ingest([ev(at(10), "prompt"), ev(at(10, gap))])
    assert total(eng) == (gap * 60 if gap <= T else 0)


@pytest.mark.parametrize("gap", [1, G - 1, G, G + 1, T])
def test_a_pause_between_tool_calls_without_turns_counts_up_to_ai_gap(live, gap):
    cfg, db, ing, eng, clock = live
    clock.t = at(13)
    ing.ingest([ev(at(10), agent="le-chat"), ev(at(10, gap), agent="le-chat")])
    assert total(eng) == (gap * 60 if gap <= G else 0)


def test_activity_alone_counts_nothing(live):
    """Weak signals (a title change, MCP chatter) continue work that is going on, never start it."""
    cfg, db, ing, eng, clock = live
    clock.t = at(10, 3)
    ing.ingest([ev(at(10), "activity", session="x"), ev(at(10, 2), "activity", session="x"),
                ev(at(10, 3), "session_start", session="y"), ev(at(10, 3), "activity", session="y")])
    clock.t = at(10, 4)
    assert total(eng) == 0 and summary(eng)["live_from_ms"] is None
    ing.ingest([ev(at(10, 4), session="x")])   # work ...
    clock.t = at(10, 6)
    ing.ingest([ev(at(10, 6), "activity", session="x")])   # ... goes on
    assert total(eng) == 2 * 60
    clock.t = at(10, 7)
    assert total(eng) == 3 * 60


def test_parallel_agents_never_double_count(live):
    """Two agents at work at once: a minute is a minute."""
    cfg, db, ing, eng, clock = live
    clock.t = at(12)
    ing.ingest([ev(at(10), "prompt", agent="claude-code", session="cc"),
                ev(at(10, 10), "turn_end", agent="claude-code", session="cc", duration_ms=10 * MIN)]
               + [ev(at(10, 5) + k * 30_000, agent="le-chat", session="n") for k in range(21)])
    s = summary(eng)
    agents = {x["name"]: x["total_seconds"] for x in s["agents"]}
    assert s["total_seconds"] == 15 * 60   # 10:00-10:15
    assert agents["claude-code"] >= 5 * 60 and agents["le-chat"] >= 5 * 60


# ----------------------------------------------------------------- live counter
@pytest.mark.parametrize("confirm", ["tool", "usage", "activity", "turn_end"])
def test_next_event_confirms_the_pause_without_a_jump(live, confirm):
    cfg, db, ing, eng, clock = live
    clock.t = at(10)
    ing.ingest([ev(at(10), "prompt")])
    clock.t = at(10, T - 1)
    before = total(eng)
    ing.ingest([ev(clock.t, confirm)])
    assert before == total(eng) == (T - 1) * 60
    clock.t = at(12)   # the same in a stream of tool calls, within ai_gap
    ing.ingest([ev(at(12), agent="le-chat", session="n")])
    clock.t = at(12, G - 1)
    before = total(eng)
    ing.ingest([ev(clock.t, confirm, agent="le-chat", session="n")])
    assert before == total(eng) == (T - 1 + G - 1) * 60


def test_your_prompt_after_a_silent_pause_drops_it(live):
    """No turn end came (the turn was interrupted): the silence before your next prompt was yours."""
    cfg, db, ing, eng, clock = live
    clock.t = at(10, 2)
    ing.ingest([ev(at(10), "prompt"), ev(at(10, 2))])
    clock.t = at(10, 6)
    assert total(eng) == 6 * 60   # provisionally: the AI may still be working
    ing.ingest([ev(at(10, 6), "prompt")])
    assert total(eng) == 2 * 60
    clock.t = at(10, 8)
    assert total(eng) == (2 + 2) * 60


def test_a_break_is_dropped_and_stays_dropped(live):
    """During a pause the counter keeps ticking; when the timeout passes without events the pause
    was a break: it disappears at once and the counter stays at the last event."""
    cfg, db, ing, eng, clock = live
    clock.t = at(10, 3)
    ing.ingest([ev(at(10), "prompt"), ev(at(10, 3))])
    for m in range(int(T) + 1):
        clock.t = at(10, 3 + m)
        assert total(eng) == (3 + m) * 60
    for t in (at(10, 3 + T) + 1, at(10, 40), at(10, 59)):
        clock.t = t
        assert total(eng) == 3 * 60
    clock.t = at(11)  # coming back with a new prompt, the old numbers stay
    ing.ingest([ev(at(11), "prompt")])
    assert total(eng) == 3 * 60
    clock.t = at(11, 4)
    assert total(eng) == (3 + 4) * 60


def test_going_to_sleep_adds_nothing(live):
    cfg, db, ing, eng, clock = live
    for m in range(0, 31, 2):  # 23:00-23:30, then off to bed
        clock.t = at(23, m)
        ing.ingest([ev(clock.t, agent="claude-code", session="night")])
    clock.t = at(9, d=NEXT)
    assert total(eng) == 30 * 60
    assert total(eng, NEXT) == 0


def test_random_traffic_never_jumps(live):
    """Several agents, random pauses and turns, the dashboard polls every 2 minutes: the counter never
    grows faster than the clock, and what was settled (counts whatever comes next) stays: it goes down
    only by the open pause it showed provisionally, when that turns out not to be AI work."""
    cfg, db, ing, eng, clock = live
    rnd = random.Random(7)
    times, t = [], at(9)
    while t < at(17):
        t += max(1, int(rnd.expovariate(1 / 60_000))) if rnd.random() < 0.93 else rnd.randint(3, 40) * MIN
        times.append(t)

    def settled(now: int) -> float:
        clock.t = now + 60 * MIN   # by then every open pause has run out
        v = total(eng)
        clock.t = now
        return v

    prev = prev_settled = None
    i, poll, drops = 0, at(9), 0
    while poll <= at(18):
        while i < len(times) and times[i] <= poll:
            clock.t = times[i]
            r = rnd.random()
            ing.ingest([ev(times[i], "prompt" if r < .1 else "turn_end" if r < .2 else "tool",
                           agent=rnd.choice(["opencode", "claude-code", "le-chat"]), session=str(rnd.randint(1, 3)))])
            i += 1
        clock.t = poll
        cur = total(eng)
        if prev is not None:
            grew = cur - prev
            assert grew <= 120.1, f"jumped by {grew:.0f} s in a 2-minute poll"  # totals are rounded to 0.1 s
            assert cur >= prev_settled - 0.1
            drops += grew < 0
        prev, prev_settled = cur, settled(poll)
        poll += 2 * MIN
    assert drops > 0  # the traffic does have breaks and interrupted turns


def test_live_fields(live):
    cfg, db, ing, eng, clock = live
    clock.t = at(10, 2)
    ing.ingest([ev(at(10), "prompt"), ev(at(10, 2))])
    s = summary(eng)
    assert (s["as_of_ms"], s["live_from_ms"], s["live_until_ms"]) == (at(10, 2), at(10, 2), at(10, 2 + T))
    clock.t = at(10, 7)
    s = summary(eng)
    assert s["total_seconds"] == 7 * 60 and s["live_until_ms"] == at(10, 2 + T)
    clock.t = at(10, 2 + T) + 1
    s = summary(eng)
    assert s["live_from_ms"] is None and s["live_until_ms"] is None and s["total_seconds"] == 2 * 60
    clock.t = at(11)   # a stream of tool calls runs out sooner
    ing.ingest([ev(at(11), agent="le-chat", session="n")])
    s = summary(eng)
    assert (s["live_from_ms"], s["live_until_ms"]) == (at(11), at(11, G))
    clock.t = at(11, 1)   # another agent starts a turn: it is the one growing now
    ing.ingest([ev(at(11, 1), "prompt", agent="claude-code", session="b")])
    s = summary(eng)
    assert (s["live_from_ms"], s["live_until_ms"]) == (at(11, 1), at(11, G))
    assert summary(eng, agent="claude-code")["live_until_ms"] == at(11, G)
    assert summary(eng, agent="le-chat")["live_until_ms"] is None
    assert summary(eng, agent="opencode")["live_until_ms"] is None
    clock.t = at(11, 3)
    ing.ingest([ev(at(11, 3), "turn_end", agent="claude-code", session="b")])
    s = summary(eng)
    assert (s["live_from_ms"], s["live_until_ms"]) == (at(11), at(11, G))
    assert s["total_seconds"] == (2 + 3) * 60
    clock.t = at(11, G + 1)   # the tool stream went quiet: its open pause is dropped
    s = summary(eng)
    assert s["live_from_ms"] is None and s["total_seconds"] == (2 + 2) * 60


def test_client_clock_ahead_is_clamped(live):
    """An event stamped in the future (client clock ahead) must not book time that hasn't happened."""
    cfg, db, ing, eng, clock = live
    clock.t = at(10)
    ing.ingest([ev(at(10, 5))])
    assert db.connect().execute("SELECT ts FROM heartbeats").fetchone()[0] == at(10)
    assert total(eng) == 0
    clock.t = at(10, 3)
    assert total(eng) == 180


def test_pause_across_midnight_is_split(live):
    cfg, db, ing, eng, clock = live
    clock.t = at(23, 56)
    ing.ingest([ev(at(23, 56), "prompt")])
    clock.t = at(0, 3, d=NEXT)  # the open pause runs over midnight
    assert total(eng) == 4 * 60 and total(eng, NEXT) == 3 * 60
    assert summary(eng)["live_until_ms"] is None  # "now" is not in that day any more
    s = summary(eng, NEXT)
    assert (s["live_from_ms"], s["live_until_ms"]) == (at(23, 56), at(23, 56 + T))
    clock.t = at(0, 4, d=NEXT)
    ing.ingest([ev(at(0, 4, d=NEXT))])  # ... and the next event confirms it
    clock.t = at(2, d=NEXT)
    assert total(eng) == 4 * 60 and total(eng, NEXT) == 4 * 60


def test_long_silent_turn_is_filled_up_to_max_turn(live):
    cfg, db, ing, eng, clock = live
    clock.t = at(18)
    ing.ingest([ev(at(10), "prompt"), ev(at(10, 25), "turn_end", duration_ms=25 * MIN)])
    assert total(eng) == 25 * 60  # the whole turn, although it was silent for longer than the timeout
    ing.ingest([ev(at(14), "prompt", session="b"), ev(at(15), "turn_end", session="b", duration_ms=60 * MIN)])
    assert total(eng) == 25 * 60  # too long to be a real turn (waiting for a permission): a break


def test_events_at_the_same_moment_keep_their_natural_order(live):
    """Timestamps tie (clients with second resolution, clamped clocks): a session start comes before
    the prompt, work before the turn end, whatever their ids."""
    cfg, db, ing, eng, clock = live
    clock.t = at(11)
    ing.ingest([ev(at(10), "prompt", id="1"), ev(at(10), "session_start", id="2"),
                ev(at(10, 10), id="3"),                                 # 10 minutes: only a turn has them
                ev(at(10, 12), "turn_end", id="4"), ev(at(10, 12), id="5"),
                ev(at(10, 15), id="6")])                                # after the turn: not AI time
    assert total(eng) == 12 * 60


def test_a_late_event_changes_the_rest_of_its_session(live):
    """A prompt that comes late (queued offline) makes a turn of the tool calls after it, as far as
    they go -- also in days already cached."""
    cfg, db, ing, eng, clock = live
    start = at(22, d=DAY - timedelta(days=1))
    stream = [ev(start + k * 10 * MIN) for k in range(1, 156)]   # 26 hours of tool calls, 10 minutes apart
    clock.t = stream[-1]["ts"]
    ing.ingest(stream)
    r = TimeRange("r", DAY - timedelta(days=1), NEXT, TZ)
    assert eng.summary(r)["total_seconds"] == 0   # too far apart for tool calls without a turn
    ing.ingest([ev(start, "prompt")])
    cold = StatsEngine(cfg, db)
    cold.clock = clock
    assert eng.summary(r)["total_seconds"] == cold.summary(r)["total_seconds"] == 155 * 10 * 60


def test_imported_history_counts_by_the_same_rules(live):
    """History imported from transcripts has no event types: a user message starts work, the rest is work."""
    cfg, db, ing, eng, clock = live
    conn = db.connect()
    rows = [(at(10), "user"), (at(10, .5), "assistant"), (at(10, 1), "tool"), (at(10, 2), "assistant"),
            (at(10, 5), "user"), (at(10, 6), "assistant")]   # 10:02-10:05: you read and typed
    conn.executemany("INSERT INTO heartbeats(session_id, source, ts, kind) VALUES ('opencode:old', 'opencode', ?, ?)",
                     rows)
    conn.commit()
    eng.invalidate()
    clock.t = at(12)
    assert total(eng) == (2 + 1) * 60


# ----------------------------------------------------------------- determinism
def _traffic(seed=3, n=200, start=None):
    """Event streams of a few agents with sticky sessions: session starts, turns (prompt, tools, usage,
    turn end, sometimes with its duration), titles, session ends, and a tool-only chat over MCP."""
    rnd = random.Random(seed)
    out, t = [], start or at(0, 30)
    turns: dict[str, int] = {}   # session -> start of its running turn
    for _ in range(n):
        t += rnd.choice([0, 0, 5_000, 20_000, 40_000, 2 * MIN, 4 * MIN, 7 * MIN, 12 * MIN, 50 * MIN])
        agent, session = rnd.choice(["opencode", "claude-code", "le-chat"]), str(rnd.randint(1, 2))
        key, kw = agent + session, {}
        if agent == "le-chat":
            typ = rnd.choice(["tool", "tool", "activity"])
        elif key in turns:
            typ = rnd.choice(["tool", "tool", "usage", "activity", "turn_end", "turn_end", "prompt"])
        else:
            typ = rnd.choice(["session_start", "prompt", "prompt", "tool", "activity", "session_end"])
        if typ == "prompt":
            turns[key] = t
        elif typ in ("turn_end", "session_end"):
            if typ == "turn_end" and rnd.random() < .5:
                kw["duration_ms"] = t - turns[key]
            turns.pop(key, None)
        out.append(ev(t, typ, agent=agent, session=session, machine=rnd.choice(["makey", "laptop"]),
                      files=[f"/opt/P{rnd.randint(1, 2)}/x.py"] if rnd.random() < .3 else None, **kw))
    return out


def _numbers(eng, d0=DAY, d1=NEXT):
    s = eng.summary(TimeRange("r", d0, d1, TZ))
    pick = lambda k: {x["name"]: x["total_seconds"] for x in s[k]}
    return s["total_seconds"], pick("agents"), pick("machines")


@pytest.mark.parametrize("after", [0, 2, 30])   # minutes after the last event (open pauses or not)
def test_delivery_order_and_batching_do_not_matter(tmp_path, after):
    evs = _traffic()
    now = evs[-1]["ts"] + after * MIN
    results = []
    for name, plan in (("one", [evs]), ("each", [[e] for e in evs]), ("rev", [[e] for e in reversed(evs)]),
                       ("chunks", [evs[i:i + 7] for i in range(0, len(evs), 7)])):
        cfg, db, ing, eng, clock = make(tmp_path, f"{name}{after}")
        clock.t = evs[-1]["ts"]
        for b in plan:
            ing.ingest([dict(e) for e in b])
        clock.t = now
        results.append(_numbers(eng))
    assert results[0][0] > 0
    assert all(r == results[0] for r in results[1:])


def test_warm_caches_match_a_cold_engine(live):
    """Incremental ingest across UTC and local midnights with warm caches == a fresh engine, also when
    events come late (a late prompt or turn end changes the rest of its session)."""
    cfg, db, ing, eng, clock = live
    rnd = random.Random(11)
    d0 = DAY - timedelta(days=2)
    t = at(0, d=d0) - 40 * MIN
    ranges = [TimeRange("r", d0 + timedelta(days=i), d0 + timedelta(days=j), TZ) for i in range(4) for j in range(i, 4)]
    types = ["session_start", "prompt", "prompt", "tool", "tool", "usage", "activity", "turn_end", "session_end"]
    while t < at(6, d=NEXT):
        batch = []
        if rnd.random() < .15:   # an event that comes late, alone (up to 40 hours)
            batch.append(ev(t - rnd.randint(1, 40 * 60) * MIN, rnd.choice(types), agent=rnd.choice(["a", "b"]),
                            session=str(rnd.randint(1, 2))))
        for _ in range(rnd.randint(1, 6) if not batch else 0):
            t += rnd.choice([20_000, 2 * MIN, 9 * MIN, 14 * MIN, 31 * MIN, 3 * 60 * MIN])
            late = rnd.randint(1, 5 * 60) * MIN if rnd.random() < .1 else 0
            batch.append(ev(t - late, rnd.choice(types), agent=rnd.choice(["a", "b"]),
                            session=str(rnd.randint(1, 2)), duration_ms=rnd.choice([0, 0, 4 * MIN])))
        clock.t = t + rnd.choice([0, 1000, 5 * MIN, 20 * MIN])
        ing.ingest(batch)
        warm = [eng.summary(r)["total_seconds"] for r in ranges] + [eng.streaks(TZ)["longest"]]
        cold_eng = StatsEngine(cfg, db)
        cold_eng.clock = clock
        cold = [cold_eng.summary(r)["total_seconds"] for r in ranges] + [cold_eng.streaks(TZ)["longest"]]
        assert warm == cold


@pytest.mark.parametrize("now,busy", [(at(22), False), (at(11, 40), True)])   # the latter with an open pause
def test_all_endpoints_agree(tmp_path, now, busy):
    cfg = Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist")
    app = create_app(cfg)
    clock = Clock(at(22))
    app.state.vt.engine.clock = app.state.vt.ingestor.clock = clock
    c = TestClient(app)
    H = {"X-API-Key": "k"}
    evs = [e for e in _traffic(5) if e["ts"] <= now - 3 * MIN]
    if busy:   # a turn going on right now
        evs.append(ev(now - 3 * MIN, "prompt", session="busy", files=["/opt/P1/x.py"]))
    assert c.post("/api/v1/events", headers=H, json={"events": evs}).status_code == 200
    clock.t = now
    q = {"start": DAY.isoformat(), "end": DAY.isoformat()}
    s = c.get("/api/v1/stats", params=q, headers=H).json()
    tot = s["total_seconds"]
    assert tot > 0 and {"as_of_ms", "live_from_ms", "live_until_ms"} <= set(s)
    assert (s["live_from_ms"] == now - 3 * MIN) if busy else True
    for k in ("agents", "languages", "projects", "models", "machines", "activity"):
        assert sum(x["total_seconds"] for x in s[k]) == pytest.approx(tot, abs=1), k
    hours = c.get("/api/v1/insights/hours", params=q, headers=H).json()
    assert sum(h["total_seconds"] for h in hours["hours"]) == pytest.approx(tot, abs=1)
    days = c.get("/api/v1/summaries", params=q, headers=H).json()
    assert days["cumulative_total"]["total_seconds"] == pytest.approx(tot, abs=1)
    dur = c.get("/api/v1/durations", params={"date": DAY.isoformat()}, headers=H).json()
    assert dur["total"]["total_seconds"] == pytest.approx(tot, abs=1)
    ses = c.get("/api/v1/sessions", params={**q, "limit": 500}, headers=H).json()
    assert sum(x["active"]["total_seconds"] for x in ses["data"]) == pytest.approx(tot, abs=1)
    cal = c.get("/api/v1/calendar", params=q, headers=H).json()
    assert cal["data"][0]["total_seconds"] == pytest.approx(tot, abs=1)


# ----------------------------------------------------------------- migration
def _sessions(seed=9):
    """Realistic streams: hook agents (session start, turns of tool calls and model steps ending with
    a turn end, session end) and a tool-only chat over MCP."""
    rnd = random.Random(seed)
    out = []
    for k in range(8):
        t = at(9) + k * 37 * MIN
        kw = dict(agent=rnd.choice(["claude-code", "codex"]), session=f"s{k}", integration="hook")
        out.append(ev(t, "session_start", **kw))
        for _ in range(rnd.randint(1, 4)):
            t += rnd.randint(5, 300) * 1000
            out.append(ev(t, "prompt", **kw))
            start = t
            for _ in range(rnd.randint(0, 6)):
                t += rnd.randint(1, 120) * 1000
                out.append(ev(t, rnd.choice(["tool", "tool", "usage"]), **kw,
                              files=[f"/opt/P/{i}.py" for i in range(rnd.randint(0, 2))]))
            t += rnd.randint(1, 120) * 1000
            out.append(ev(t, "turn_end", duration_ms=t - start if rnd.random() < .7 else 0, **kw))
        if rnd.random() < .8:
            out.append(ev(t + rnd.randint(5, 600) * 1000, "session_end", **kw))
    t, kw = at(14), dict(agent="le-chat", session="n", integration="mcp-remote")
    out.append(ev(t, "session_start", **kw))
    for _ in range(30):
        t += rnd.randint(1, 400) * 1000
        out.append(ev(t, rnd.choice(["tool", "tool", "activity"]), **kw))
    return out


def legacy_layout(conn) -> None:
    """Back to the layout before v6: one heartbeats table with the strings in it."""
    conn.execute("CREATE TABLE heartbeats_v5 AS SELECT * FROM heartbeats")
    for stmt in ("DROP VIEW heartbeats", "DROP TABLE hb", "DROP TABLE strs",
                 "ALTER TABLE heartbeats_v5 RENAME TO heartbeats"):
        conn.execute(stmt)
    conn.commit()


@pytest.fixture
def text_ids(monkeypatch):
    """Event ids stored as they come, as before v6 (to build an old database)."""
    import vibetime.db
    import vibetime.events
    for mod in (vibetime.db, vibetime.events):
        monkeypatch.setattr(mod, "eid_key", lambda e: e)
    return monkeypatch


def test_old_heartbeats_get_their_event_types_back(tmp_path, text_ids):
    """v2 -> v3: heartbeats stored without their event type get it back from what is left."""
    cfg, db, ing, eng, clock = make(tmp_path)
    clock.t = at(18)
    ing.ingest(_sessions())
    q = "SELECT id, etype FROM heartbeats ORDER BY id"
    conn = db.connect()
    want = [tuple(r) for r in conn.execute(q)]
    assert {r[1] for r in want} == {"session_start", "prompt", "tool", "usage", "tick", "turn_end",
                                     "session_end", "activity"}
    legacy_layout(conn)
    conn.execute("ALTER TABLE heartbeats DROP COLUMN etype")
    conn.commit()
    assert [tuple(r) for r in Database(cfg.database).connect().execute(q)] == want


HB_COLS = ("id, session_id, source, ts, kind, etype, project_root, language, file, model, tool, is_write, "
           "machine, branch")


def test_heartbeats_are_compacted_without_changing_anything(tmp_path, text_ids):
    """v5 -> v6: the strings of the heartbeats go to a table of their own (each once) and event ids
    become 64-bit keys. Every row reads back the same, the numbers stay, events sent before the upgrade
    are still recognised when retried, and processes opening the old file at once are fine."""
    import threading
    cfg, db, ing, eng, clock = make(tmp_path)
    clock.t = at(18)
    events = _sessions()
    ing.ingest(events)
    conn = db.connect()
    q = f"SELECT {HB_COLS} FROM heartbeats ORDER BY id"
    want, want_summary = [tuple(r) for r in conn.execute(q)], summary(eng)
    legacy_layout(conn)
    text_ids.undo()   # real keys from here on
    opened, errors = [], []

    def open_db():
        try:
            opened.append(Database(cfg.database))
        except Exception as e:   # pragma: no cover - the assertion below shows it
            errors.append(e)
    threads = [threading.Thread(target=open_db) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(opened) == 3
    db2 = opened[0]
    c2 = db2.connect()
    assert c2.execute("SELECT type FROM sqlite_master WHERE name = 'heartbeats'").fetchone()[0] == "view"
    assert db2.get_meta("schema_version") == "6"
    assert [tuple(r) for r in c2.execute(q)] == want
    eng2 = StatsEngine(cfg, db2)
    ing2 = EventIngestor(cfg, db2, on_change=eng2.invalidate)
    eng2.clock = ing2.clock = clock
    assert summary(eng2) == want_summary
    r = ing2.ingest(events)
    assert r["accepted"] == 0 and r["duplicates"] == len(events)
    assert [tuple(r) for r in c2.execute(q)] == want


def test_event_keys_keep_the_rows_of_an_event_together():
    from vibetime.db import eid_key
    k = eid_key("abc")
    assert [eid_key(f"abc#{i}") - k for i in range(1, 10)] == list(range(1, 10))   # further files
    assert eid_key("abc~0") - k == 16 and eid_key("abc~7") - k == 23              # generation ticks
    assert len({eid_key(f"e{i}") >> 12 for i in range(10_000)}) == 10_000
    assert eid_key(None) is None and eid_key(42) == 42


def test_money_is_wiped_from_old_databases(tmp_path):
    """v3 -> v4: the cost column goes away with everything agents reported in it (not even left in free
    pages or the WAL); the rest of the data stays as it was."""
    cfg, db, ing, eng, clock = make(tmp_path)
    clock.t = at(18)
    ing.ingest(_sessions())
    conn = db.connect()
    q = "SELECT * FROM sessions ORDER BY id"
    want = [tuple(r) for r in conn.execute(q)]
    conn.execute("ALTER TABLE sessions ADD COLUMN cost REAL NOT NULL DEFAULT 0")
    conn.execute("UPDATE sessions SET cost = 'dollars-35.7-marker'")   # REAL affinity keeps it as text
    conn.commit()
    files = [cfg.database, cfg.database.with_name(cfg.database.name + "-wal")]
    assert any(b"dollars-35.7-marker" in f.read_bytes() for f in files if f.exists())
    db = Database(cfg.database)
    conn = db.connect()
    assert "cost" not in {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
    assert [tuple(r) for r in conn.execute(q)] == want
    assert db.get_meta("schema_version") == "6"
    assert not any(b"dollars-35.7-marker" in f.read_bytes() for f in files if f.exists())
