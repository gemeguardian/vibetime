"""Anti-abuse, gently: nothing here changes counted time or loses an event of a real client.

* `IngestLimiter` -- per-account budgets for POST /api/v1/events: requests a minute, events an hour
  and a day. Over budget the server answers 429 + Retry-After; the client keeps its queue and resends
  later (it only parks a batch on 400/413/422), so a burst is delayed, never dropped. The defaults are
  ~100x what heavy real use sends.
* `flag_days` -- soft marks for days that look farmed rather than worked: very long days several days
  in a row, a session whose events tick like a script, a long "turn" with next to no events, or hours
  of "work" without a single tool call, token or edit. Shown on the public profile and by
  `vibetime-server flags`; the stats themselves stay untouched.
"""
from __future__ import annotations

import math
import statistics
import threading
import time
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import date, timedelta

from .timeutil import TimeRange, day_start_ms

H = 3_600_000
MARATHON_MS = 16 * H     # a day this long ...
MARATHON_RUN = 3         # ... this many days in a row
SESSION_MIN_MS = H       # a session is judged only for days it counts at least this much
ROBOT_MIN_GAPS = 20      # evenly spaced events: at least this many gaps ...
ROBOT_MAX_CV = 0.3       # ... with stdev / mean below this (real sessions measure >= 1.0)
SPARSE_PER_HOUR = 4      # fewer work events per counted hour (a single turn end fills 30 min)

REASONS = ("marathon", "robotic", "sparse", "empty")

_WORK = ("SELECT DISTINCT ts FROM heartbeats WHERE session_id=? AND ts>=? AND ts<? AND kind != 'activity' "
         "AND COALESCE(etype, '') NOT IN ('tick', 'activity', 'session_start', 'session_end') ORDER BY ts")
_USAGE = ("SELECT COALESCE(SUM(tokens_input + tokens_output + tokens_reasoning + tokens_cache_read + "
          "tokens_cache_write + lines_added + lines_removed + n_tools), 0) FROM session_usage "
          "WHERE session_id=? AND bucket>=? AND bucket<?")
_FILES = "SELECT 1 FROM heartbeats WHERE session_id=? AND ts>=? AND ts<? AND file IS NOT NULL LIMIT 1"


class IngestLimiter:
    """Sliding windows over 1-minute buckets, per account (all its machines and tokens together).
    Kept in memory by each server process: with `[server] workers = N` an account could get up to N
    times the budget in theory (the defaults are ~100x real use, the point is to stop floods)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.buckets: dict[int, deque] = defaultdict(deque)   # uid -> [[minute, requests, events], ...]
        self.clock = time.time

    def _rules(self):
        c = self.cfg
        return ((1, 1, c.ingest_requests_per_minute), (60, 2, c.ingest_events_per_hour),
                (1440, 2, c.ingest_events_per_day))

    def check(self, uid: int, events: int, dry: bool = False) -> int | None:
        """None if a request with `events` events may pass (and it is counted unless dry),
        else the seconds to wait. A request into an empty window always passes, so a single
        batch bigger than a budget is never stuck."""
        now = self.clock()
        minute = int(now // 60)
        with self.lock:
            q = self.buckets[uid]
            while q and q[0][0] <= minute - 1440:
                q.popleft()
            for window, col, limit in self._rules():
                if limit <= 0:
                    continue
                inside = [b for b in q if b[0] > minute - window]
                used = sum(b[col] for b in inside)
                need = 1 if col == 1 else events
                if used and used + need > limit:
                    freed = 0
                    for b in inside:   # oldest first: wait until enough of the window has slid out
                        freed += b[col]
                        if used - freed + need <= limit:
                            return max(1, math.ceil((b[0] + window) * 60 - now))
                    return window * 60
            if not dry:
                if q and q[-1][0] == minute:
                    q[-1][1] += 1
                    q[-1][2] += events
                else:
                    q.append([minute, 1, events])
            if not q:
                del self.buckets[uid]
        return None


def _session_days(segments, tz, start: date, n_days: int) -> dict[tuple[str, date], int]:
    """Counted ms per (session, local day); segments are already clipped to the range."""
    dates = [start + timedelta(days=i) for i in range(n_days)]
    bounds = [day_start_ms(d, tz) for d in dates] + [day_start_ms(start + timedelta(days=n_days), tz)]
    per: dict[tuple[str, date], int] = defaultdict(int)
    for s in segments:
        a, i = s.start, bisect_right(bounds, s.start) - 1
        while a < s.end and 0 <= i < n_days:
            b = min(s.end, bounds[i + 1])
            per[(s.session_id, dates[i])] += b - a
            a, i = b, i + 1
    return per


def flag_days(engine, tz, start: date, end: date) -> dict[date, list[dict]]:
    """Days in [start, end] (local dates) that look farmed: {date: [{reason, ...details}]}."""
    tr = TimeRange("custom", start, end, tz)
    out: dict[date, list[dict]] = defaultdict(list)

    days = engine.aggregate(tr).days
    run: list[date] = []
    for d in [*sorted(d for d, ms in days.items() if ms >= MARATHON_MS), None]:
        if run and (d is None or d != run[-1] + timedelta(days=1)):
            if len(run) >= MARATHON_RUN:
                for x in run:
                    out[x].append({"reason": "marathon", "hours": round(days[x] / H, 1), "days_in_row": len(run)})
            run = []
        if d is not None:
            run.append(d)

    with engine.db.use() as conn:
        per = _session_days(engine.segments(tr.start_ms, tr.end_ms), tz, start, tr.days)
        for (sid, d), ms in sorted(per.items()):
            if ms < SESSION_MIN_MS:
                continue
            a, b = day_start_ms(d, tz), day_start_ms(d + timedelta(days=1), tz)
            hours = ms / H
            base = {"session": sid, "hours": round(hours, 1)}
            ts = [r[0] for r in conn.execute(_WORK, (sid, a, b))]
            gaps = [y - x for x, y in zip(ts, ts[1:]) if y - x >= 1000]   # same-second bursts are one beat
            if len(gaps) >= ROBOT_MIN_GAPS:
                mean = statistics.fmean(gaps)
                if statistics.pstdev(gaps) < ROBOT_MAX_CV * mean:
                    out[d].append({"reason": "robotic", **base, "every_s": round(mean / 1000)})
                    continue
            if len(ts) < SPARSE_PER_HOUR * hours:
                out[d].append({"reason": "sparse", **base, "events": len(ts)})
                continue
            if not conn.execute(_USAGE, (sid, a, b)).fetchone()[0] and not conn.execute(_FILES, (sid, a, b)).fetchone():
                out[d].append({"reason": "empty", **base})
        return dict(sorted(out.items()))


class FlagCache:
    """Flags are cheap but not free (a year of segments): keep them for a few minutes."""

    def __init__(self, ttl_s: float = 600):
        self.ttl = ttl_s
        self.lock = threading.Lock()
        self.data: dict[tuple, tuple[float, dict]] = {}

    def get(self, uid: int, engine, tz, start: date, end: date) -> dict[date, list[dict]]:
        key = (uid, str(tz), start, end)
        now = time.monotonic()
        with self.lock:
            hit = self.data.get(key)
            if hit and hit[0] > now:
                return hit[1]
        res = flag_days(engine, tz, start, end)
        with self.lock:
            if len(self.data) > 1000:
                self.data = {k: v for k, v in self.data.items() if v[0] > now}
            self.data[key] = (now + self.ttl, res)
        return res


def public_flags(flags: dict[date, list[dict]]) -> list[dict]:
    """What a public profile shows: dates and reason codes only (no sessions)."""
    return [{"date": d.isoformat(), "reasons": sorted({f["reason"] for f in fs}, key=REASONS.index)}
            for d, fs in flags.items()]
