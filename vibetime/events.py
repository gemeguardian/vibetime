"""Client events -> heartbeats + live session aggregates.

Every AI coding tool reports through the `vibetime` client (hooks, plugins, MCP).
Each event becomes one heartbeat per touched file (or one without a file) that keeps
the event type (the duration engine tells AI work from waiting for you by it); a
turn/usage event with a duration is filled with ticks so long generations count.
Language, project and model are carried forward inside a session (WakaTime-like),
and back-filled into earlier heartbeats of the session once first known.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field

from .agents import normalize_model
from .config import Config
from .db import CHANGES_KEPT, Database, USAGE_BUCKET_MS, USAGE_COLS, eid_key
from .languages import WEAK_LANGUAGES, language_for_command, language_for_path
from .projects import SERVER_PROJECT

log = logging.getLogger("vibetime.events")

KINDS = {
    "session_start": "user", "prompt": "user",
    "tool": "tool", "file": "tool",
    "usage": "assistant", "turn_end": "assistant",
    "session_end": "activity", "activity": "activity",
}
MIN_TS = 946_684_800_000  # 2000-01-01

# a heartbeat row here: the columns of the `heartbeats` view without the id; hb stores its strings as ids
HB_INSERT = ("INSERT OR IGNORE INTO hb(sid, source, ts, kind, etype, project, language, file, model, tool, is_write, "
             "eid, machine, branch) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
STRINGS_AT = (0, 1, 3, 4, 5, 6, 7, 8, 9, 12, 13)

# Cold session lookups use the (sid, ts) index. Each attribute can have last been
# reported at a different time; do not assume they all live on the latest row.
def _latest(column: str, extra: str = "") -> str:
    return (f"(SELECT v.s FROM hb h JOIN strs v ON v.id=h.{column} "
            f"WHERE h.sid=session.id {extra} ORDER BY h.ts DESC, h.id DESC LIMIT 1)")


_STRONG_LANG = f"AND v.s NOT IN ({','.join('?' * len(WEAK_LANGUAGES))})"
_CONTEXT_SQL = (
    f"SELECT {_latest('language', _STRONG_LANG)}, {_latest('project', 'AND v.s != ?')}, "
    f"{_latest('model')}, {_latest('branch')} FROM strs session WHERE session.s=?"
)
_USAGE_UPSERT = (
    f"INSERT INTO session_usage(session_id, bucket, {', '.join(USAGE_COLS)}) "
    f"VALUES ({','.join('?' * (2 + len(USAGE_COLS)))}) "
    "ON CONFLICT(session_id, bucket) DO UPDATE SET " + ", ".join(f"{c}={c}+excluded.{c}" for c in USAGE_COLS)
)


@dataclass(slots=True)
class _Ctx:
    lang: str | None = None
    hint: str | None = None
    project: str | None = None
    model: str | None = None
    branch: str | None = None


@dataclass
class _Agg:
    agent: str
    native: str
    first: int
    last: int
    prompts: int = 0
    responses: int = 0
    tools: int = 0
    beats: int = 0
    tokens: list[int] = field(default_factory=lambda: [0, 0, 0, 0, 0])
    added: int = 0
    removed: int = 0
    title: str | None = None
    cwd: str | None = None
    parent: str | None = None
    model: str | None = None
    machine: str | None = None
    version: str | None = None
    integration: str | None = None
    usage: dict = field(default_factory=dict)   # bucket -> [tokens x5, prompts, tools, added, removed]


def _s(v, n: int) -> str | None:
    if v is None:
        return None
    v = str(v).strip()
    return v[:n] if v else None


def _ts(v) -> int | None:
    try:
        t = float(v)
    except (TypeError, ValueError):
        return None
    if t < 1e11:  # seconds
        t *= 1000
    return int(t)


class EventIngestor:
    def __init__(self, cfg: Config, db: Database, on_change=None):
        self.cfg = cfg
        self.db = db
        self.on_change = on_change
        self._ctx: OrderedDict[str, _Ctx] = OrderedDict()
        self._rev: int | None = None   # the `changes` row the contexts above are up to date with
        self._ids: dict[str, int] = {}   # strs ids of strings (never change; dropped with a rolled back batch)
        self.clock = lambda: int(time.time() * 1000)   # epoch ms; replaced in tests

    @staticmethod
    def _default_models(conn) -> dict[str, str]:
        """This account's own setting (meta `default_models`, JSON {agent: model}): the model an agent's
        events count under when they don't name one (remote MCP clients like Notion AI never do)."""
        row = conn.execute("SELECT value FROM meta WHERE key='default_models'").fetchone()
        try:
            raw = json.loads(row[0]) if row else {}
        except (TypeError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(a): m for a, v in raw.items() if (m := normalize_model(v if isinstance(v, str) else None))}

    # ------------------------------------------------------------ context
    def _context(self, conn, sid: str) -> _Ctx:
        ctx = self._ctx.get(sid)
        if ctx is not None:
            self._ctx.move_to_end(sid)
            return ctx
        row = conn.execute(_CONTEXT_SQL, (*WEAK_LANGUAGES, SERVER_PROJECT, sid)).fetchone()
        ctx = _Ctx(lang=row[0], project=row[1], model=row[2], branch=row[3]) if row else _Ctx()
        self._ctx[sid] = ctx
        if len(self._ctx) > 5000:
            self._ctx.popitem(last=False)
        return ctx

    def _str(self, conn, s: str | None) -> int | None:
        """The strs id of a string, added if new (inside the ingest transaction)."""
        if s is None:
            return None
        i = self._ids.get(s)
        if i is None:
            row = conn.execute("SELECT id FROM strs WHERE s=?", (s,)).fetchone()
            i = row[0] if row else conn.execute("INSERT INTO strs(s) VALUES (?)", (s,)).lastrowid
            if len(self._ids) >= 100_000:
                self._ids.clear()
            self._ids[s] = i
        return i

    def _insert(self, conn, row: tuple) -> bool:
        """Store one heartbeat; False if its event id is there already (a retry)."""
        v = list(row)
        for k in STRINGS_AT:
            v[k] = self._str(conn, v[k])
        v[11] = eid_key(v[11])
        return conn.execute(HB_INSERT, v).rowcount > 0

    # ------------------------------------------------------------ ingest
    def ingest(self, events: list[dict], client: dict | None = None, ip: str | None = None) -> dict:
        client = client or {}
        now = int(self.clock())
        accepted = duplicates = skipped = too_old = 0
        # replays / back-dated history: a real client never holds an event longer than its 30-day queue
        oldest = now - self.cfg.max_event_age_ms if self.cfg.max_event_age_ms > 0 else MIN_TS
        lo = hi = None   # time span touched by this batch (for cache invalidation)
        aggs: dict[str, _Agg] = {}
        backfill: dict[str, dict[str, str]] = {}
        tick = max(10, self.cfg.generation_tick_seconds) * 1000
        default_machine = _s(client.get("machine"), 64) or "unknown"
        with self.db.write_lock, self.db.use() as conn:
            try:
                # other server processes may write this database too: take its write lock up front, and
                # if anyone else wrote since our last batch, the carried-forward contexts may be stale
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                rev = conn.execute("SELECT COALESCE(MAX(rev), 0) FROM changes").fetchone()[0]
                if rev != self._rev:
                    self._ctx.clear()
                defaults = self._default_models(conn)
                for ev in events:
                    agent = _s(ev.get("agent"), 64) or "custom"
                    ts = _ts(ev.get("ts"))
                    if agent in self.cfg.ignore_agents or ts is None or ts < MIN_TS or ts > now + 3_600_000:
                        skipped += 1
                        continue
                    ts = min(ts, now)   # a client clock running ahead must not book time that hasn't happened
                    if ts < oldest:
                        skipped += 1
                        too_old += 1
                        continue
                    native = _s(ev.get("session"), 200) or "default"
                    sid = f"{agent}:{native}"
                    etype = ev.get("type") if ev.get("type") in KINDS else "activity"
                    kind = KINDS[etype]
                    eid = _s(ev.get("id"), 120) or uuid.uuid4().hex
                    machine = _s(ev.get("machine"), 64) or default_machine
                    tool = _s(ev.get("tool"), 80)
                    is_write = bool(ev.get("is_write"))
                    # Stage metadata until the first INSERT confirms this is not a retry.
                    # Replaying an old event must not rewind the current project or model.
                    prev = self._context(conn, sid)
                    model = normalize_model(ev.get("model")) or (None if prev.model else defaults.get(agent))
                    ctx = _Ctx(lang=prev.lang, project=prev.project, model=model or prev.model,
                               hint=language_for_command(_s(ev.get("command"), 2000)) or prev.hint,
                               branch=_s(ev.get("branch"), 120) or prev.branch)
                    bf = {"model": model} if model and prev.model is None else {}
                    ev_project = (_s(ev.get("project"), 1000) or "").rstrip("/") or None

                    files = []
                    for f in (ev.get("files") or [])[:10]:
                        if isinstance(f, str):
                            f = {"path": f}
                        if isinstance(f, dict) and (path := _s(f.get("path"), 1000)):
                            files.append((path, (_s(f.get("project"), 1000) or "").rstrip("/") or ev_project))
                    rows = []
                    for i, (path, proj) in enumerate(files or [(None, ev_project)]):
                        lang = language_for_path(path) if path else None
                        if lang and lang not in WEAK_LANGUAGES:
                            if ctx.lang is None:
                                bf["language"] = lang
                            ctx.lang = lang
                        if proj and proj != SERVER_PROJECT:
                            if ctx.project is None:
                                bf["project"] = proj
                            ctx.project = proj
                        rows.append((sid, agent, ts, kind, etype, proj or ctx.project, lang or ctx.lang or ctx.hint,
                                     path and path[:500], ctx.model, tool, int(is_write),
                                     eid if i == 0 else f"{eid}#{i}", machine, ctx.branch))
                    if not self._insert(conn, rows[0]):
                        duplicates += 1
                        continue
                    self._ctx[sid] = ctx
                    if bf:
                        backfill.setdefault(sid, {}).update(bf)
                    for r in rows[1:]:
                        self._insert(conn, r)
                    n_beats = len(rows)
                    lo = ts if lo is None else min(lo, ts)
                    hi = ts if hi is None else max(hi, ts)
                    dur = _ts(ev.get("duration_ms")) if ev.get("duration_ms") else None
                    dur = int(ev.get("duration_ms") or 0) if dur is not None else 0
                    if etype in ("turn_end", "usage") and 0 < dur <= self.cfg.max_turn_ms:
                        t, i = ts - dur, 0
                        lo = min(lo, t)
                        while t < ts - 1000:
                            self._insert(conn, (sid, agent, t, "assistant", "tick", ctx.project, ctx.lang or ctx.hint,
                                                None, ctx.model, None, 0, f"{eid}~{i}", machine, ctx.branch))
                            t += tick
                            i += 1
                            n_beats += 1
                    accepted += 1
                    self._aggregate(aggs, sid, agent, native, ts, etype, ev, n_beats, model, machine)

                for sid, a in aggs.items():
                    self._upsert_session(conn, sid, a, now)
                for sid, fields in backfill.items():
                    s = self._str(conn, sid)
                    first = conn.execute("SELECT MIN(ts) FROM hb WHERE sid=?", (s,)).fetchone()[0]
                    if first is not None and lo is not None:
                        lo = min(lo, first)
                    # A file, its project and the model often arrive together. Scan the session once.
                    sets = ", ".join(f"{col}=COALESCE({col}, ?)" for col in fields)
                    missing = " OR ".join(f"{col} IS NULL" for col in fields)
                    values = [self._str(conn, v) for v in fields.values()]
                    conn.execute(f"UPDATE hb SET {sets} WHERE sid=? AND ({missing})", (*values, s))
                ids = list(aggs)
                for k in range(0, len(ids), 500):   # a late prompt / turn end changes the rest of its session
                    part = ids[k:k + 500]
                    last = conn.execute(f"SELECT MAX(ended_at) FROM sessions WHERE id IN ({','.join('?' * len(part))})",
                                        part).fetchone()[0]
                    if last is not None and hi is not None:
                        hi = max(hi, last)
                    self._recompute(conn, part)
                if client.get("machine") or accepted:
                    conn.execute(
                        "INSERT INTO clients(machine, version, os, arch, first_seen, last_seen, last_ip, events) "
                        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(machine) DO UPDATE SET "
                        "version=COALESCE(excluded.version, version), os=COALESCE(excluded.os, os), "
                        "arch=COALESCE(excluded.arch, arch), last_seen=excluded.last_seen, "
                        "last_ip=excluded.last_ip, events=events+excluded.events",
                        (default_machine, _s(client.get("version"), 40), _s(client.get("os"), 20),
                         _s(client.get("arch"), 20), now, now, ip, accepted))
                if accepted:   # what the stats caches of other processes drop (StatsEngine._sync)
                    rev = conn.execute("INSERT INTO changes(lo, hi) VALUES (?, ?)", (lo, hi)).lastrowid
                    if rev % 500 == 0:
                        conn.execute("DELETE FROM changes WHERE rev <= ?", (rev - CHANGES_KEPT,))
                conn.commit()
                self._rev = rev
            except Exception:
                conn.rollback()
                self._ctx.clear()   # it may hold the context of events that were not stored
                self._ids.clear()   # and ids of strings that were not
                self._rev = None
                raise
        if accepted and self.on_change:
            self.on_change(lo, hi)
        return {"accepted": accepted, "duplicates": duplicates, "skipped": skipped, "too_old": too_old,
                "sessions": len(aggs)}

    @staticmethod
    def _aggregate(aggs: dict[str, _Agg], sid: str, agent: str, native: str, ts: int, etype: str, ev: dict,
                   n_beats: int, model: str | None, machine: str) -> None:
        a = aggs.get(sid)
        if a is None:
            a = aggs[sid] = _Agg(agent=agent, native=native, first=ts, last=ts)
        dur = int(ev.get("duration_ms") or 0) if isinstance(ev.get("duration_ms"), (int, float)) else 0
        a.first = min(a.first, ts - max(0, dur))
        a.last = max(a.last, ts)
        a.beats += n_beats
        u = a.usage.setdefault((ts // USAGE_BUCKET_MS) * USAGE_BUCKET_MS, [0] * len(USAGE_COLS))
        if etype == "prompt":
            a.prompts += 1
            u[5] += 1
        elif etype == "turn_end":
            a.responses += 1
        elif etype == "tool":
            a.tools += 1
            u[6] += 1
        tk = ev.get("tokens") or {}
        if isinstance(tk, dict):
            for i, k in enumerate(("input", "output", "reasoning", "cache_read", "cache_write")):
                try:
                    v = max(0, int(tk.get(k) or 0))
                except (TypeError, ValueError):
                    continue
                a.tokens[i] += v
                u[i] += v
        try:
            add, rem = max(0, int(ev.get("lines_added") or 0)), max(0, int(ev.get("lines_removed") or 0))
            a.added += add
            a.removed += rem
            u[7] += add
            u[8] += rem
        except (TypeError, ValueError):
            pass
        a.title = _s(ev.get("title"), 300) or a.title
        a.cwd = a.cwd or _s(ev.get("cwd"), 1000)
        a.parent = a.parent or (f"{agent}:{ev['parent_session']}" if _s(ev.get("parent_session"), 200) else None)
        a.model = model or a.model
        a.machine = machine
        a.version = _s(ev.get("agent_version"), 40) or a.version
        a.integration = _s(ev.get("integration"), 20) or a.integration

    @staticmethod
    def _upsert_session(conn, sid: str, a: _Agg, now: int) -> None:
        conn.execute(
            "INSERT INTO sessions(id, source, native_id, title, cwd, parent_id, model, started_at, ended_at, "
            "n_prompts, n_responses, n_tools, n_heartbeats, tokens_input, tokens_output, tokens_reasoning, "
            "tokens_cache_read, tokens_cache_write, lines_added, lines_removed, fingerprint, ingested_at, "
            "machine, agent_version, integration, last_event_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'live',?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "title=COALESCE(excluded.title, title), cwd=COALESCE(cwd, excluded.cwd), "
            "parent_id=COALESCE(parent_id, excluded.parent_id), model=COALESCE(excluded.model, model), "
            "started_at=MIN(COALESCE(started_at, excluded.started_at), excluded.started_at), "
            "ended_at=MAX(COALESCE(ended_at, 0), excluded.ended_at), "
            "n_prompts=n_prompts+excluded.n_prompts, n_responses=n_responses+excluded.n_responses, "
            "n_tools=n_tools+excluded.n_tools, n_heartbeats=n_heartbeats+excluded.n_heartbeats, "
            "tokens_input=tokens_input+excluded.tokens_input, tokens_output=tokens_output+excluded.tokens_output, "
            "tokens_reasoning=tokens_reasoning+excluded.tokens_reasoning, "
            "tokens_cache_read=tokens_cache_read+excluded.tokens_cache_read, "
            "tokens_cache_write=tokens_cache_write+excluded.tokens_cache_write, "
            "lines_added=lines_added+excluded.lines_added, lines_removed=lines_removed+excluded.lines_removed, "
            "ingested_at=excluded.ingested_at, machine=COALESCE(excluded.machine, machine), "
            "agent_version=COALESCE(excluded.agent_version, agent_version), "
            "integration=COALESCE(excluded.integration, integration), last_event_at=excluded.last_event_at",
            (sid, a.agent, a.native, a.title, a.cwd, a.parent, a.model, a.first, a.last, a.prompts, a.responses,
             a.tools, a.beats, *a.tokens, a.added, a.removed, now, a.machine, a.version,
             a.integration, now))
        rows = [(sid, b, *v) for b, v in a.usage.items() if any(v)]
        if rows:
            conn.executemany(_USAGE_UPSERT, rows)

    def _recompute(self, conn, sessions: list[str]) -> None:
        """Rank the affected sessions together. Count compact ids first, then look up
        only the distinct names instead of expanding every heartbeat through the view."""
        ids = {self._str(conn, sid): sid for sid in sessions}
        marks = ",".join("?" * len(ids))

        def ranked(column, order, *args):
            return conn.execute(
                f"SELECT counts.sid, s.s FROM ("
                f"SELECT sid, {column} AS value, COUNT(*) AS n FROM hb "
                f"WHERE sid IN ({marks}) AND {column} IS NOT NULL GROUP BY sid, {column}"
                f") counts JOIN strs s ON s.id=counts.value ORDER BY counts.sid, {order}",
                (*ids, *args))

        langs = {key: [] for key in ids}
        projects = {}
        # Break ties by name, not by the order in which strings entered the database.
        for key, name in ranked("language", "n DESC, s.s DESC"):
            if len(langs[key]) < 10:
                langs[key].append(name)
        for key, name in ranked("project", "(s.s=?), n DESC, s.s", SERVER_PROJECT):
            projects.setdefault(key, name)
        conn.executemany(
            "UPDATE sessions SET languages=?, project_root=COALESCE(?, project_root) WHERE id=?",
            ((json.dumps(langs[key], ensure_ascii=False), projects.get(key), sid) for key, sid in ids.items()))
