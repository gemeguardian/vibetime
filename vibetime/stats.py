"""Duration engine: heartbeats -> attributed time segments -> aggregates.

Only the time the AI works counts: not the time an agent is merely open, nor the time you spend
reading its answer and typing the next prompt. A session (one agent conversation) is a chain of
events, and each event has a class:

  session_start / session_end   the agent was opened / closed
  prompt                        you sent a request: the AI starts working
  tool, file, usage, tick       the AI works (tool calls, edits, model steps, ticks of a long turn)
  activity                      a weak signal (title change, protocol chatter): it continues work that
                                is going on, but never starts it
  turn_end                      the AI answered: from now on it waits for you

A pause between two consecutive events of a session counts fully when the AI was busy during it --
it opens with a prompt or work and closes with work or the turn end -- and it is not longer than
`timeout` minutes (15) inside a turn, or `ai_gap` minutes (5) in a stream of tool calls without
prompts and turn ends (e.g. chat apps that report only their tool calls over MCP). Every other pause
is yours and counts nothing: after a turn end or a session start, before your next prompt, a break.
So opening Claude Code and sending nothing adds nothing, and reading / typing between turns is free.

Parallel sessions never double count: a moment covered by several sessions goes to the one whose
pause started last (a minute is a minute). Long silent turns are filled with ticks on ingest (see
events.py), so a turn counts from its prompt to its end.

The pause after the latest event of a busy session is still open: while it is within its limit it
counts up to "now", so the counter ticks with the wall clock and the next event never makes it jump.
If nothing comes in time, or the next event is your prompt (the turn was interrupted), it was not AI
work and is dropped.
"""
from __future__ import annotations

import os
import threading
import time
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable

from .agents import AGENT_LABELS
from .config import Config
from .db import USAGE_COLS, Database
from .models import group_models, matches as model_matches
from .projects import SERVER_PROJECT, pterodactyl_server_name
from .timeutil import TimeRange, duration_obj, local_date

DIMENSIONS = ("languages", "projects", "agents", "models", "machines", "sessions")
ACTIVITY = {"user": "prompting", "assistant": "generating", "tool": "tools", "activity": "other"}

# Event classes, in their order at equal timestamps. Imported history has no event type: a user
# message starts work, everything else is work.
OPEN, START, WORK, NEUTRAL, STOP, CLOSE = range(6)
CLASS_SQL = ("CASE COALESCE(etype, CASE kind WHEN 'user' THEN 'prompt' WHEN 'activity' THEN 'activity' "
             "ELSE 'tool' END) WHEN 'session_start' THEN 0 WHEN 'prompt' THEN 1 WHEN 'activity' THEN 3 "
             "WHEN 'turn_end' THEN 4 WHEN 'session_end' THEN 5 ELSE 2 END")
MARKS = "(0, 1, 4, 5)"          # the classes that set the state of a session on their own
# State of a session between events: waiting for the user / tool calls without turns / inside a turn.
IDLE, AUTO, TURN = 0, 1, 2
BUSY_ENDS = (WORK, NEUTRAL, STOP)  # a busy pause counts when the next event is one of these


def _step(state: int, cls: int) -> int:
    """The state of a session after an event of class `cls`."""
    if cls == START:
        return TURN
    if cls == WORK:
        return TURN if state == TURN else AUTO
    if cls == NEUTRAL:
        return state
    return IDLE


def _union(pauses: list[tuple]) -> list[tuple]:
    """Disjoint pieces (start, end, row) covering the union of pauses (start, end, session id, row):
    a moment covered by several pauses goes to the one that started last (ties: by session id)."""
    pauses.sort(key=lambda p: (p[0], p[2]))
    out: list[tuple] = []
    # Starts arrive in priority order. A newer pause wins until it ends, so we only
    # have to retain older pauses that will outlast it. Ends decrease up the stack.
    stack: list[tuple] = []
    i, n, t = 0, len(pauses), 0
    while i < n or stack:
        if not stack:
            t = pauses[i][0]
        while i < n and pauses[i][0] <= t:
            pause = pauses[i]
            while stack and stack[-1][1] <= pause[1]:
                stack.pop()
            stack.append(pause)
            i += 1
        _, e, _, row = stack[-1]
        if i < n and pauses[i][0] < e:
            e = pauses[i][0]
        else:
            stack.pop()
        out.append((t, e, row))
        t = e
    return out


@dataclass(slots=True)
class Segment:
    start: int
    end: int
    source: str
    project: str | None    # display name (aliases applied)
    project_root: str | None
    language: str | None
    model: str | None
    session_id: str
    kind: str
    machine: str | None = None

    @property
    def ms(self) -> int:
        return self.end - self.start


CHUNK_MS = 86_400_000          # segment cache granularity (UTC days)
MAX_TIMEOUT_MS = 240 * 60_000  # largest idle timeout the API accepts
RUN_CHUNKS = 7                 # chunks one query of _build covers at most: the rows of a week in memory, not a year


class StatsEngine:
    """Segments are cached per UTC-day chunk; ingest only invalidates the chunks it touched,
    so "all time" ranges stay warm while agents keep sending events.

    Several server processes may share a database: every ingest also logs the span it touched in
    the `changes` table, and each engine applies the rows it has not seen before it reads its cache
    (`_sync`)."""

    def __init__(self, cfg: Config, db: Database):
        self.cfg = cfg
        self.db = db
        self._chunks: dict[tuple[int, int], list[Segment]] = {}   # (timeout, chunk id) -> segments
        self._mod: dict[int, int] = {}                            # chunk id -> change counter
        self._cache_lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._parts: dict[tuple, Part] = {}                        # (timeout, tz, filters, chunk) -> aggregates
        self._open_cache: tuple | None = None                      # ((version, timeout, now), pauses, pieces)
        self._strs: dict = {}                                      # one shared copy of every string in segments
        self._seen: int | None = None                              # the latest `changes` row applied
        self._floor = 0                                            # version of the latest full invalidation
        self.version = 0
        self.clock = lambda: int(time.time() * 1000)               # epoch ms; replaced in tests

    def now_ms(self) -> int:
        return int(self.clock())

    # ------------------------------------------------------------ plumbing
    def invalidate(self, lo_ms: int | None = None, hi_ms: int | None = None) -> None:
        """Forget cached segments around [lo_ms, hi_ms] (everything when no bounds are given)."""
        self._drop(None if lo_ms is None or hi_ms is None else [(lo_ms, hi_ms)])

    def _drop(self, spans: list[tuple[int, int]] | None) -> None:
        with self._cache_lock:
            self.version += 1
            if spans is None:
                self._chunks.clear()
                self._parts.clear()
                self._mod.clear()
                self._strs.clear()
                self._floor = self.version   # results of builds started before this are not stored
                return
            hit: set[int] = set()
            for lo_ms, hi_ms in spans:
                hit.update(range((lo_ms - MAX_TIMEOUT_MS) // CHUNK_MS, (hi_ms + MAX_TIMEOUT_MS) // CHUNK_MS + 1))
            for k in [k for k in self._chunks if k[1] in hit]:
                del self._chunks[k]
            for k in [k for k in self._parts if k[-1] in hit]:
                del self._parts[k]
            for c in hit:
                self._mod[c] = self.version

    def _sync(self) -> None:
        """Apply what other server processes wrote to the database since the last read: each ingest
        logs the span it touched in `changes`, the cached days around those spans are dropped."""
        with self.db.use() as conn:
            top = conn.execute("SELECT COALESCE(MAX(rev), 0) FROM changes").fetchone()[0]
            seen = self._seen
            if seen is None or top == seen:   # None: the first read, nothing is cached yet
                self._seen = top
                return
            rows = conn.execute("SELECT rev, lo, hi FROM changes WHERE rev > ? ORDER BY rev",
                                (seen,)).fetchall() if top > seen else []
        if rows and rows[0][0] == seen + 1:
            self._drop([(lo, hi) for _, lo, hi in rows])
        else:   # the log was trimmed past us, or the file was replaced
            self._drop(None)
        self._seen = max(top, rows[-1][0]) if rows else top

    def project_display(self, root: str | None) -> str | None:
        if root is None:
            return None
        alias = self.cfg.project_aliases.get(root)
        if alias:
            return alias
        if root == SERVER_PROJECT:
            return SERVER_PROJECT
        if self.cfg.pterodactyl_names and root.startswith("/var/lib/pterodactyl/"):
            name = pterodactyl_server_name(root)
            if name:
                return name
        return os.path.basename(root.rstrip("/")) or root

    def _ignored(self, root: str | None, name: str | None) -> bool:
        ig = self.cfg.ignore_projects
        return bool(ig) and (root in ig or name in ig)

    def first_activity(self, tz) -> date | None:
        with self.db.use() as conn:
            row = conn.execute("SELECT MIN(ts) FROM heartbeats").fetchone()
        return local_date(row[0], tz) if row and row[0] else None

    def _limits(self, timeout: int) -> dict[int, int]:
        """The longest pause that still counts, by session state."""
        return {TURN: timeout, AUTO: min(timeout, self.cfg.ai_gap_ms)}

    def _chunk_segments(self, a: int, b: int, timeout: int) -> dict[int, list[Segment]]:
        with self._cache_lock:
            got = {c: self._chunks.get((timeout, c)) for c in range(a, b + 1)}
        if any(v is None for v in got.values()):
            with self._build_lock:   # one builder at a time; others then hit the cache
                with self._cache_lock:
                    got = {c: self._chunks.get((timeout, c)) for c in range(a, b + 1)}
                missing = [c for c, v in got.items() if v is None]
                if missing:
                    got.update(self._build(missing, timeout))
        return got

    @staticmethod
    def _clip(segs: list[Segment], start_ms: int, end_ms: int) -> list[Segment]:
        out = []
        for s in segs:
            if s.end <= start_ms or s.start >= end_ms:
                continue
            if s.start < start_ms or s.end > end_ms:
                s = Segment(max(s.start, start_ms), min(s.end, end_ms), s.source, s.project,
                            s.project_root, s.language, s.model, s.session_id, s.kind, s.machine)
            out.append(s)
        return out

    def segments(self, start_ms: int, end_ms: int, timeout_ms: int | None = None) -> list[Segment]:
        """Segments inside [start_ms, end_ms) sorted by start, never past "now" (open pauses count up
        to now)."""
        timeout = timeout_ms if timeout_ms is not None else self.cfg.timeout_ms
        now = self.now_ms()
        end_ms = min(end_ms, now)
        if end_ms <= start_ms:
            return []
        a, b = start_ms // CHUNK_MS, (end_ms - 1) // CHUNK_MS
        self._sync()
        got = self._chunk_segments(a, b, timeout)
        out: list[Segment] = []
        for c in range(a, b + 1):
            if c == a or c == b:
                out.extend(self._clip(got[c], start_ms, end_ms))
            else:
                out.extend(got[c])
        extra = self._open_segments(timeout, now, start_ms, end_ms)
        if extra:
            out = sorted(out + extra, key=lambda s: s.start)
        return out

    def aggregate(self, tr: TimeRange, timeout_ms: int | None = None, *, now_ms: int | None = None,
                  **filters) -> "Part":
        """All aggregates of a range, merged from cached per-chunk partials."""
        timeout = timeout_ms if timeout_ms is not None else self.cfg.timeout_ms
        now = now_ms if now_ms is not None else self.now_ms()
        start, end = tr.start_ms, min(tr.end_ms, now)
        out = Part()
        if end <= start:
            return out
        a, b = start // CHUNK_MS, (end - 1) // CHUNK_MS
        fkey = tuple(sorted((k, v) for k, v in filters.items() if v))
        self._sync()
        with self._cache_lock:
            version = self.version
        got = self._chunk_segments(a, b, timeout)
        for c in range(a, b + 1):
            if c * CHUNK_MS >= start and (c + 1) * CHUNK_MS <= end:
                key = (timeout, str(tr.tz), fkey, c)
                with self._cache_lock:
                    part = self._parts.get(key)
                if part is None:
                    part = Part.of(self.filtered(got[c], **filters), tr.tz)
                    with self._cache_lock:
                        if len(self._parts) > 50_000:
                            self._parts.clear()
                        if self._mod.get(c, self._floor) <= version:
                            self._parts[key] = part
            else:
                part = Part.of(self.filtered(self._clip(got[c], start, end), **filters), tr.tz)
            out.add(part)
        extra = self._open_segments(timeout, now, start, end)
        if extra:
            out.add(Part.of(self.filtered(extra, **filters), tr.tz))
        return out

    def _open_segments(self, timeout: int, now: int, start: int, end: int) -> list[Segment]:
        # Even a live turn crossing midnight can't reach back further than the timeout.
        if end <= now - timeout:
            return []
        return self._clip(self._open(timeout, now)[1], start, end)

    def _open(self, timeout: int, now: int) -> tuple[list[tuple[int, int, Segment]], list[Segment]]:
        """The pauses open right now and the segments they add.

        An open pause is the pause after the latest event of a busy session (inside a turn or a tool
        stream) while it is within its limit: (start, expires, Segment(start, now)). It counts
        provisionally (the counter ticks) and is dropped if nothing comes in time. Together the open
        pauses add the parts of [earliest start, now] that no finished pause covers; each part goes
        to the latest open pause started before it, the same rule as for finished pauses."""
        key = (self.version, timeout, now)
        cached = self._open_cache
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        with self.db.use() as conn:
            lim = self._limits(timeout)
            pauses: list[tuple[int, int, Segment]] = []
            # Narrow down to the latest timestamp per session before expanding string IDs
            # through the view. For ties, keep the final event in the same order as _build.
            rows = conn.execute(
                "WITH latest AS (SELECT sid, MAX(ts) AS ts FROM hb INDEXED BY hb_ts WHERE ts >= ? GROUP BY sid) "
                f"SELECT session_id, ts, {CLASS_SQL} AS c, source, project_root, language, model, kind, machine "
                "FROM heartbeats WHERE id IN (SELECT h.id FROM latest JOIN hb h USING (sid, ts)) "
                "ORDER BY ts, c, event_id, id", (now - timeout,))
            latest = {row[0]: row for row in rows}
            for sid, ts, cls, source, root, lang, model, kind, machine in latest.values():
                if ts > now or cls in (OPEN, STOP, CLOSE):
                    continue
                state = TURN if cls == START else self._state_before(conn, sid, ts + 1)
                if state == IDLE or now - ts > lim[state]:
                    continue
                name = self.project_display(root)
                if self._ignored(root, name):
                    continue
                kind = "assistant" if cls == START else kind
                pauses.append((ts, ts + lim[state], Segment(ts, now, source, name, root, lang, model, sid, kind, machine)))
            pauses.sort(key=lambda p: (p[0], p[2].session_id))
            pieces: list[Segment] = []
            if pauses and pauses[0][0] < now:
                first = pauses[0][0]
                got = self._chunk_segments(first // CHUNK_MS, (now - 1) // CHUNK_MS, timeout)
                k, n = 0, len(pauses)

                def fill(x: int, y: int) -> None:   # a stretch no finished pause covers
                    nonlocal k
                    while x < y:
                        while k + 1 < n and pauses[k + 1][0] <= x:
                            k += 1
                        e = pauses[k + 1][0] if k + 1 < n and pauses[k + 1][0] < y else y
                        p = pauses[k][2]
                        pieces.append(Segment(x, e, p.source, p.project, p.project_root, p.language, p.model,
                                              p.session_id, p.kind, p.machine))
                        x = e
                pos = first
                for c in sorted(got):
                    for s in got[c]:
                        if s.end <= pos or s.start >= now:
                            continue
                        if s.start > pos:
                            fill(pos, s.start)
                        pos = max(pos, s.end)
                if pos < now:
                    fill(pos, now)
            self._open_cache = (key, pauses, pieces)
            return pauses, pieces

    def live_window(self, tr: TimeRange, timeout_ms: int | None = None, *, now_ms: int | None = None,
                    **filters) -> tuple[int, int] | None:
        """(start, end) of the growth going on right now: since `start` (the latest open pause, i.e.
        the latest event of a session the AI is busy in) the total grows with the clock, and it keeps
        doing so until `end` -- the earliest moment an open pause can run out (capped at the range
        end) -- unless new events arrive. None unless "now" is in the range and the growing pause
        passes the filters."""
        timeout = timeout_ms if timeout_ms is not None else self.cfg.timeout_ms
        now = now_ms if now_ms is not None else self.now_ms()
        if not tr.start_ms <= now < tr.end_ms:
            return None
        self._sync()
        pauses, _ = self._open(timeout, now)
        if not pauses or not self.filtered([pauses[-1][2]], **filters):
            return None
        return pauses[-1][0], min(min(p[1] for p in pauses), tr.end_ms)

    @staticmethod
    def _state_before(conn, sid: str, bound: int) -> int:
        """The state of a session after all its heartbeats before `bound` (epoch ms), as the walk in
        `_build` leaves it: TURN after a prompt; otherwise AUTO if work came after the latest session
        start / turn end / session end (or, without them, at all), else IDLE."""
        mark = conn.execute(
            f"SELECT ts, c FROM (SELECT ts, {CLASS_SQL} AS c, event_id, id FROM heartbeats "
            f"WHERE session_id = ? AND ts < ?) WHERE c IN {MARKS} "
            "ORDER BY ts DESC, c DESC, event_id DESC, id DESC LIMIT 1", (sid, bound)).fetchone()
        if mark is not None and mark[1] == START:
            return TURN
        # work after the mark? (at the same timestamp it comes after a session start only)
        ts, same = (mark[0], mark[1] == OPEN) if mark is not None else (0, True)
        worked = conn.execute(
            f"SELECT 1 FROM (SELECT ts, {CLASS_SQL} AS c FROM heartbeats WHERE session_id = ? AND ts >= ? "
            "AND ts < ?) WHERE c = 2 AND (ts > ? OR ?) LIMIT 1", (sid, ts, bound, ts, int(same))).fetchone()
        return AUTO if worked else IDLE

    def _build(self, chunk_ids: list[int], timeout: int) -> dict[int, list[Segment]]:
        """Compute segments for the given chunks (contiguous runs share one query).

        Each session is walked in event order (ties by class, then event id, so equal timestamps give
        the same result in any arrival order); its busy pauses within the limits are merged over all
        sessions with `_union`. The latest pause of a session is not here: it is still open and
        depends on the clock (see `_open`).
        """
        with self._cache_lock:
            version = self.version
        runs: list[list[int]] = []
        for c in sorted(chunk_ids):
            if runs and runs[-1][1] == c - 1 and c - runs[-1][0] < RUN_CHUNKS:
                runs[-1][1] = c
            else:
                runs.append([c, c])
        built: dict[int, list[Segment]] = {c: [] for c in chunk_ids}
        names: dict[str | None, str | None] = {}
        ignored: dict[str | None, bool] = {}
        if len(self._strs) > 200_000:
            self._strs.clear()
        one = self._strs.setdefault   # the rows repeat a few thousand distinct strings: keep one copy of each
        with self.db.use() as conn:
            lim = self._limits(timeout)
            for ca, cb in runs:
                lo, hi = ca * CHUNK_MS, (cb + 1) * CHUNK_MS
                w0 = lo - timeout   # a pause that starts earlier ends before `lo`
                cur = conn.cursor()
                cur.row_factory = None
                by_session: dict[str, list[tuple]] = defaultdict(list)
                for row in cur.execute(
                        f"SELECT session_id, ts, {CLASS_SQL} AS c, source, project_root, language, model, kind, machine "
                        "FROM heartbeats WHERE ts >= ? AND ts <= ? ORDER BY ts, c, event_id, id", (w0, hi + timeout)):
                    by_session[row[0]].append(row)
                pauses: list[tuple] = []
                for sid, rows in by_session.items():
                    if len(rows) < 2:
                        continue
                    state = self._state_before(conn, sid, w0) if rows[0][2] in (WORK, NEUTRAL) else IDLE
                    for j in range(len(rows) - 1):
                        row, nxt = rows[j], rows[j + 1]
                        state = _step(state, row[2])
                        if state == IDLE or nxt[2] not in BUSY_ENDS:
                            continue   # not AI time: you are reading / typing, or the agent is just open
                        ts, end = row[1], nxt[1]
                        if not 0 < end - ts <= lim[state] or end <= lo or ts >= hi:
                            continue   # a tie, a break, or a pause outside these chunks
                        root = row[4]
                        if root not in names:
                            names[root] = name = self.project_display(root)
                            ignored[root] = self._ignored(root, name)
                        if not ignored[root]:
                            pauses.append((ts, end, sid, row))
                for s, e, row in _union(pauses):
                    s, e = max(s, lo), min(e, hi)
                    sid, _, cls, source, root, lang, model, kind, machine = row
                    if cls == START:
                        kind = "assistant"   # the AI working on your prompt
                    name = one(names[root], names[root])
                    sid, source, root, lang = one(sid, sid), one(source, source), one(root, root), one(lang, lang)
                    model, kind, machine = one(model, model), one(kind, kind), one(machine, machine)
                    c = s // CHUNK_MS
                    while s < e:   # split at chunk borders
                        ce = min(e, (c + 1) * CHUNK_MS)
                        built[c].append(Segment(s, ce, source, name, root, lang, model, sid, kind, machine))
                        s, c = ce, c + 1
            with self._cache_lock:
                for c, segs in built.items():
                    if self._mod.get(c, self._floor) <= version:   # skip chunks invalidated while building
                        self._chunks[(timeout, c)] = segs
            return built

    def warm(self, tz) -> None:
        """Pre-build the year of segments/aggregates the dashboard needs (called at startup)."""
        from .timeutil import resolve_range
        try:
            self.aggregate(resolve_range("last_year", tz))
            self.streaks(tz)
        except Exception:   # best effort
            pass

    # ------------------------------------------------------------ filters
    @staticmethod
    def filtered(segs: Iterable[Segment], agent: str | None = None, project: str | None = None,
                 language: str | None = None, model: str | None = None,
                 machine: str | None = None) -> list[Segment]:
        if not (agent or project or language or model or machine):
            return list(segs)

        # Parse once, not for every heartbeat. IDs and root paths are case-sensitive.
        agents = set(agent.split(",")) if agent else None
        roots = set(project.split(",")) if project else set()
        projects = {name.lower() for name in roots}
        languages = set(language.lower().split(",")) if language else None
        models = set(model.lower().split(",")) if model else None
        machines = set(machine.lower().split(",")) if machine else None
        return [
            s for s in segs
            if (not agents or s.source in agents)
            and (not projects or (s.project or "").lower() in projects or (s.project_root or "") in roots)
            and (not languages or (s.language or "").lower() in languages)
            and (not models or model_matches(s.model, models))
            and (not machines or (s.machine or "").lower() in machines)
        ]

    # ------------------------------------------------------------ aggregates
    @staticmethod
    def breakdown(acc: dict, total_ms: int, lang: str, limit: int | None = None,
                  unknown: str = "Other") -> list[dict]:
        merged: dict[str, int] = defaultdict(int)
        for name, ms in acc.items():
            merged[name or unknown] += ms
        items = sorted(merged.items(), key=lambda kv: -kv[1])
        if limit:
            items = items[:limit]
        return [{"name": name, "percent": round(ms * 100 / total_ms, 2) if total_ms else 0.0,
                 **duration_obj(ms / 1000, lang)} for name, ms in items]

    @staticmethod
    def per_day(p: "Part", tr: TimeRange) -> dict[date, int]:
        dates = (tr.start + timedelta(days=i) for i in range(tr.days))
        return {d: p.days.get(d, 0) for d in dates}

    def summary(self, tr: TimeRange, lang: str = "en", timeout_ms: int | None = None,
                limit: int | None = None, include_totals: bool = True, **filters) -> dict:
        now = self.now_ms()
        p = self.aggregate(tr, timeout_ms, now_ms=now, **filters)
        live = self.live_window(tr, timeout_ms, now_ms=now, **filters)
        total = p.total
        per_day = self.per_day(p, tr)
        active_days = sum(1 for v in per_day.values() if v > 0)
        best = max(per_day.items(), key=lambda kv: kv[1]) if per_day else None
        d = p.dims
        langs = self.breakdown(d["language"], total, lang, limit)
        return {
            **tr.as_dict(),
            **duration_obj(total / 1000, lang),
            "human_readable": self.headline(total / 1000, langs, lang, tr.name),
            "daily_average": duration_obj(total / 1000 / tr.days if tr.days else 0, lang),
            "daily_average_active_days": duration_obj(total / 1000 / active_days if active_days else 0, lang),
            "active_days": active_days,
            "best_day": {"date": best[0].isoformat(), **duration_obj(best[1] / 1000, lang)} if best and best[1] else None,
            "languages": langs,
            "projects": self.breakdown(d["project"], total, lang, limit, unknown="Unknown"),
            "agents": [dict(item, label=AGENT_LABELS.get(item["name"], item["name"]))
                       for item in self.breakdown(d["agent"], total, lang, limit)],
            "models": group_models(d["model"], total, duration_obj, lang, limit),
            "machines": self.breakdown(d["machine"], total, lang, limit, unknown="Unknown"),
            "activity": self.breakdown(d["activity"], total, lang),
            "sessions_count": len(p.sessions),
            "totals": self.session_totals(set(p.sessions), tr.start_ms, tr.end_ms) if include_totals else None,
            "as_of_ms": now,
            "live_from_ms": live[0] if live else None,
            "live_until_ms": live[1] if live else None,
        }

    def session_active(self, tr: TimeRange, timeout_ms: int | None = None) -> dict[str, int]:
        return self.aggregate(tr, timeout_ms).sessions

    def session_usage(self, ids, lo_ms: int | None = None, hi_ms: int | None = None) -> dict[str, dict]:
        """Per-session counters (tokens, prompts, tools, lines) that fall inside [lo_ms, hi_ms)."""
        cols = USAGE_COLS
        out: dict[str, dict] = {}
        ids = [i for i in ids if i]
        rng, rargs = "", []
        if lo_ms is not None:
            rng += " AND bucket >= ?"; rargs.append(lo_ms)
        if hi_ms is not None:
            rng += " AND bucket < ?"; rargs.append(hi_ms)
        with self.db.use() as conn:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                for row in conn.execute(f"SELECT session_id, {', '.join(f'SUM({c})' for c in cols)} FROM session_usage "
                                        f"WHERE session_id IN ({','.join('?' * len(chunk))}){rng} GROUP BY session_id",
                                        (*chunk, *rargs)):
                    out[row[0]] = {c: int(v or 0) for c, v in zip(cols, tuple(row)[1:])}
            return out

    def session_totals(self, ids: set[str], lo_ms: int | None = None, hi_ms: int | None = None) -> dict:
        """Tokens / prompts / tools of the sessions active in a range, counting only the part inside it."""
        cols = USAGE_COLS
        acc = [0] * len(cols)
        for u in self.session_usage(ids, lo_ms, hi_ms).values():
            acc = [a + u[c] for a, c in zip(acc, cols)]
        t = dict(zip(cols, acc))
        return {
            "tokens": {"input": int(t["tokens_input"]), "output": int(t["tokens_output"]),
                       "reasoning": int(t["tokens_reasoning"]), "cache_read": int(t["tokens_cache_read"]),
                       "cache_write": int(t["tokens_cache_write"])},
            "prompts": int(t["n_prompts"]),
            "tool_calls": int(t["n_tools"]),
            "lines_added": int(t["lines_added"]),
            "lines_removed": int(t["lines_removed"]),
        }

    @staticmethod
    def headline(seconds: float, langs: list[dict], lang: str, range_name: str) -> str:
        names = [l["name"] for l in langs if l["name"] != "Other"][:3]
        from .timeutil import humanize
        if lang == "ru":
            prefix = {"today": "Сегодня вайбкодил", "yesterday": "Вчера вайбкодил"}.get(range_name, "Вайбкодил")
        else:
            prefix = {"today": "Vibecoded today", "yesterday": "Vibecoded yesterday"}.get(range_name, "Vibecoded")
        text = f"{prefix}: {humanize(seconds, lang)}"
        return f"{text}: {', '.join(names)}" if names else text

    def daily(self, tr: TimeRange, lang: str = "en", timeout_ms: int | None = None,
              limit: int | None = 5, **filters) -> list[dict]:
        p = self.aggregate(tr, timeout_ms, **filters)
        out = []
        for i in range(tr.days):
            d = tr.start + timedelta(days=i)
            total = p.days.get(d, 0)
            dl, dp, da = p.day_dims.get(d) or ({}, {}, {})
            out.append({
                "date": d.isoformat(),
                "weekday": d.strftime("%A"),
                **duration_obj(total / 1000, lang),
                "languages": self.breakdown(dl, total, lang, limit),
                "projects": self.breakdown(dp, total, lang, limit, "Unknown"),
                "agents": self.breakdown(da, total, lang, limit),
            })
        return out

    def durations(self, tr: TimeRange, slice_by: str | None = None, timeout_ms: int | None = None,
                  merge_gap_ms: int | None = None, lang: str = "en", **filters) -> list[dict]:
        """Continuous blocks of activity (optionally split when the slice key changes)."""
        segs = self.filtered(self.segments(tr.start_ms, tr.end_ms, timeout_ms), **filters)
        return self.durations_from_segments(segs, tr.tz, slice_by, merge_gap_ms, lang)

    @staticmethod
    def durations_from_segments(segs: Iterable[Segment], tz, slice_by: str | None = None,
                                merge_gap_ms: int | None = None, lang: str = "en") -> list[dict]:
        """Build a timeline from an already selected, chronologically ordered set of segments."""
        keyf = {
            None: lambda s: None, "": lambda s: None,
            "language": lambda s: s.language, "project": lambda s: s.project,
            "agent": lambda s: s.source, "model": lambda s: s.model, "session": lambda s: s.session_id,
            "machine": lambda s: s.machine,
        }.get(slice_by)
        if keyf is None:
            raise ValueError("slice_by must be one of: language, project, agent, model, session, machine")
        tol = merge_gap_ms if merge_gap_ms is not None else 0
        blocks: list[dict] = []
        cur = None
        for s in segs:
            k = keyf(s)
            if cur is None or cur["_key"] != k or s.start - cur["_end"] > tol:
                cur = {"_key": k, "_start": s.start, "_end": s.start, "_ms": 0, "_agents": set(),
                       "_projects": defaultdict(int), "_langs": defaultdict(int)}
                blocks.append(cur)
            cur["_end"] = max(cur["_end"], s.end)
            cur["_ms"] += s.ms
            cur["_agents"].add(s.source)
            if s.project:
                cur["_projects"][s.project] += s.ms
            if s.language:
                cur["_langs"][s.language] += s.ms
        out = []
        for b in blocks:
            out.append({
                **({slice_by: b["_key"]} if slice_by else {}),
                "start": iso(b["_start"], tz), "end": iso(b["_end"], tz),
                "start_ms": b["_start"], "end_ms": b["_end"],
                **duration_obj(b["_ms"] / 1000, lang),
                "agents": sorted(b["_agents"]),
                "projects": [k for k, _ in sorted(b["_projects"].items(), key=lambda kv: -kv[1])],
                "languages": [k for k, _ in sorted(b["_langs"].items(), key=lambda kv: -kv[1])],
            })
        return out

    def hourly(self, tr: TimeRange, lang: str = "en", timeout_ms: int | None = None, **filters) -> dict:
        p = self.aggregate(tr, timeout_ms, **filters)
        hours, weekdays = p.hours, p.weekdays
        names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        return {
            **tr.as_dict(),
            "hours": [{"hour": h, **duration_obj(ms / 1000, lang)} for h, ms in enumerate(hours)],
            "weekdays": [{"weekday": names[i], **duration_obj(ms / 1000, lang)} for i, ms in enumerate(weekdays)],
            "peak_hour": max(range(24), key=lambda h: hours[h]) if any(hours) else None,
        }

    def calendar(self, tr: TimeRange, timeout_ms: int | None = None, **filters) -> list[dict]:
        per_day = self.per_day(self.aggregate(tr, timeout_ms, **filters), tr)
        mx = max(per_day.values()) if per_day else 0
        out = []
        for d, ms in per_day.items():
            level = 0 if ms == 0 else min(4, 1 + int(4 * ms / (mx + 1)))
            out.append({"date": d.isoformat(), "total_seconds": round(ms / 1000, 1), "level": level})
        return out

    def streaks(self, tz, min_seconds: int = 60, timeout_ms: int | None = None) -> dict:
        first = self.first_activity(tz)
        if not first:
            return {"current": 0, "longest": 0, "longest_start": None, "longest_end": None,
                    "today_counts": False}
        tr = TimeRange("all_time", first, datetime.now(tz).date(), tz)
        per_day = self.per_day(self.aggregate(tr, timeout_ms), tr)
        days = sorted(per_day)
        longest = run = 0
        best_end = run_start = None
        best_start = None
        for d in days:
            if per_day[d] >= min_seconds * 1000:
                run += 1
                if run == 1:
                    run_start = d
                if run > longest:
                    longest, best_start, best_end = run, run_start, d
            else:
                run = 0
        # current streak: today may still be empty without breaking the streak
        cur = 0
        today_counts = per_day.get(days[-1], 0) >= min_seconds * 1000
        idx = len(days) - 1 if today_counts else len(days) - 2
        while idx >= 0 and per_day[days[idx]] >= min_seconds * 1000:
            cur += 1
            idx -= 1
        return {"current": cur, "longest": longest,
                "longest_start": best_start.isoformat() if best_start else None,
                "longest_end": best_end.isoformat() if best_end else None,
                "today_counts": today_counts, "min_seconds_per_day": min_seconds}


class Part:
    """Additive aggregates of a set of segments (per chunk, merged per range)."""
    __slots__ = ("total", "dims", "days", "day_dims", "hours", "weekdays", "sessions")
    DIMS = ("language", "project", "agent", "model", "machine", "activity")

    def __init__(self):
        self.total = 0
        self.dims: dict[str, dict] = {k: defaultdict(int) for k in self.DIMS}
        self.days: dict[date, int] = defaultdict(int)
        self.day_dims: dict[date, tuple[dict, dict, dict]] = {}   # language / project / agent per day
        self.hours = [0] * 24
        self.weekdays = [0] * 7
        self.sessions: dict[str, int] = defaultdict(int)

    def _day(self, d: date) -> tuple[dict, dict, dict]:
        dd = self.day_dims.get(d)
        if dd is None:
            dd = self.day_dims[d] = (defaultdict(int), defaultdict(int), defaultdict(int))
        return dd

    @classmethod
    def of(cls, segs: list[Segment], tz) -> "Part":
        p = cls()
        if not segs:
            return p
        lo = min(s.start for s in segs)
        hi = max(s.end for s in segs)
        t = int(datetime.fromtimestamp(lo / 1000, tz).replace(minute=0, second=0, microsecond=0).timestamp() * 1000)
        bounds, info = [], []
        while t < hi:   # local hour boundaries covering the segments
            dt = datetime.fromtimestamp(t / 1000, tz)
            bounds.append(t)
            info.append((dt.hour, dt.weekday(), dt.date()))
            t += 3_600_000
        bounds.append(t)
        L, P, A, M, MC, ACT = (p.dims[k] for k in cls.DIMS)
        hours, weekdays, days, sess = p.hours, p.weekdays, p.days, p.sessions
        for s in segs:
            ms = s.end - s.start
            p.total += ms
            L[s.language] += ms
            P[s.project] += ms
            A[s.source] += ms
            M[s.model] += ms
            MC[s.machine] += ms
            ACT[ACTIVITY.get(s.kind, "other")] += ms
            sess[s.session_id] += ms
            i = bisect_right(bounds, s.start) - 1
            t = s.start
            while t < s.end:
                e = min(s.end, bounds[i + 1])
                h, w, d = info[i]
                x = e - t
                hours[h] += x
                weekdays[w] += x
                days[d] += x
                dl, dp, da = p._day(d)
                dl[s.language] += x
                dp[s.project] += x
                da[s.source] += x
                t, i = e, i + 1
        return p

    def add(self, o: "Part") -> None:
        self.total += o.total
        for k, src in o.dims.items():
            dst = self.dims[k]
            for n, v in src.items():
                dst[n] += v
        for d, v in o.days.items():
            self.days[d] += v
        for d, srcs in o.day_dims.items():
            for dst, src in zip(self._day(d), srcs):
                for n, v in src.items():
                    dst[n] += v
        for i in range(24):
            self.hours[i] += o.hours[i]
        for i in range(7):
            self.weekdays[i] += o.weekdays[i]
        for n, v in o.sessions.items():
            self.sessions[n] += v


def iso(ts_ms: int, tz) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz).isoformat(timespec="seconds")
