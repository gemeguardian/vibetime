"""SQLite storage: sessions, heartbeats (derived from client events) and clients."""
from __future__ import annotations

import hashlib
import re
import socket
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 6

USAGE_BUCKET_MS = 15 * 60_000   # session counters are kept per 15 minutes (fits every UTC offset)
USAGE_COLS = ("tokens_input", "tokens_output", "tokens_reasoning", "tokens_cache_read", "tokens_cache_write",
              "n_prompts", "n_tools", "lines_added", "lines_removed")

# Reopening an evicted tenant should not rewrite the schema version or dirty the WAL.
_SET_META = ("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE "
             "SET value=excluded.value WHERE meta.value IS NOT excluded.value")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id               TEXT PRIMARY KEY,          -- "<agent>:<native id>"
    source           TEXT NOT NULL,             -- agent id
    native_id        TEXT NOT NULL,
    title            TEXT,
    cwd              TEXT,
    project_root     TEXT,                      -- dominant project of the session
    parent_id        TEXT,
    model            TEXT,
    agent_mode       TEXT,
    origin           TEXT,
    started_at       INTEGER,
    ended_at         INTEGER,
    n_prompts        INTEGER NOT NULL DEFAULT 0,
    n_responses      INTEGER NOT NULL DEFAULT 0,
    n_tools          INTEGER NOT NULL DEFAULT 0,
    n_heartbeats     INTEGER NOT NULL DEFAULT 0,
    tokens_input     INTEGER NOT NULL DEFAULT 0,
    tokens_output    INTEGER NOT NULL DEFAULT 0,
    tokens_reasoning INTEGER NOT NULL DEFAULT 0,
    tokens_cache_read  INTEGER NOT NULL DEFAULT 0,
    tokens_cache_write INTEGER NOT NULL DEFAULT 0,
    lines_added      INTEGER NOT NULL DEFAULT 0,
    lines_removed    INTEGER NOT NULL DEFAULT 0,
    languages        TEXT,                      -- JSON list, most used first
    fingerprint      TEXT NOT NULL DEFAULT 'live',
    ingested_at      INTEGER NOT NULL DEFAULT 0,
    machine          TEXT,
    agent_version    TEXT,
    integration      TEXT,                      -- hook | plugin | mcp | cli | import
    last_event_at    INTEGER
);
CREATE INDEX IF NOT EXISTS sessions_started ON sessions(started_at);
CREATE INDEX IF NOT EXISTS sessions_source ON sessions(source);

-- every distinct string of the heartbeats (session ids, agents, projects, files, models, ...), once
CREATE TABLE IF NOT EXISTS strs (
    id INTEGER PRIMARY KEY,
    s  TEXT NOT NULL UNIQUE
);

-- heartbeats with their strings as strs ids (a third of the size of the strings themselves); read them
-- through the `heartbeats` view (VIEW_SQL), which has the columns of the old table
CREATE TABLE IF NOT EXISTS hb (
    id       INTEGER PRIMARY KEY,
    sid      INTEGER NOT NULL,              -- session id ("<agent>:<native id>")
    source   INTEGER NOT NULL,              -- agent id
    ts       INTEGER NOT NULL,              -- epoch ms
    kind     INTEGER NOT NULL,              -- user | assistant | tool | activity
    etype    INTEGER,                       -- event type (prompt, tool, turn_end, tick, ...); NULL: imported
    project  INTEGER,                       -- project root
    language INTEGER,
    file     INTEGER,
    model    INTEGER,
    tool     INTEGER,
    is_write INTEGER NOT NULL DEFAULT 0,    -- 0 / 1, not a strs id
    eid      INTEGER,                       -- eid_key() of the client event id; NULL: imported
    machine  INTEGER,
    branch   INTEGER
);
CREATE INDEX IF NOT EXISTS hb_ts ON hb(ts);
CREATE INDEX IF NOT EXISTS hb_session_ts ON hb(sid, ts);
CREATE UNIQUE INDEX IF NOT EXISTS hb_eid ON hb(eid) WHERE eid IS NOT NULL;

CREATE TABLE IF NOT EXISTS clients (
    machine      TEXT PRIMARY KEY,
    version      TEXT,
    os           TEXT,
    arch         TEXT,
    first_seen   INTEGER,
    last_seen    INTEGER,
    last_ip      TEXT,
    events       INTEGER NOT NULL DEFAULT 0
);

-- tokens / prompts / tools / lines of a session per 15-minute bucket, so a range counts only its own part
CREATE TABLE IF NOT EXISTS session_usage (
    session_id         TEXT NOT NULL,
    bucket             INTEGER NOT NULL,        -- epoch ms, start of the 15-minute slot
    tokens_input       INTEGER NOT NULL DEFAULT 0,
    tokens_output      INTEGER NOT NULL DEFAULT 0,
    tokens_reasoning   INTEGER NOT NULL DEFAULT 0,
    tokens_cache_read  INTEGER NOT NULL DEFAULT 0,
    tokens_cache_write INTEGER NOT NULL DEFAULT 0,
    n_prompts          INTEGER NOT NULL DEFAULT 0,
    n_tools            INTEGER NOT NULL DEFAULT 0,
    lines_added        INTEGER NOT NULL DEFAULT 0,
    lines_removed      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, bucket)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS session_usage_bucket ON session_usage(bucket);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- the time span each ingest touched: stats caches of the other server processes drop those days
CREATE TABLE IF NOT EXISTS changes (
    rev INTEGER PRIMARY KEY,
    lo  INTEGER NOT NULL,
    hi  INTEGER NOT NULL
);
"""

# (column of the `heartbeats` view, column of hb) for the strings
HB_STRINGS = (("session_id", "sid"), ("source", "source"), ("kind", "kind"), ("etype", "etype"),
              ("project_root", "project"), ("language", "language"), ("file", "file"), ("model", "model"),
              ("tool", "tool"), ("machine", "machine"), ("branch", "branch"))

VIEW_SQL = (
    """CREATE VIEW IF NOT EXISTS heartbeats AS
    SELECT h.id AS id, s.s AS session_id, src.s AS source, h.ts AS ts, k.s AS kind, et.s AS etype,
           pr.s AS project_root, lg.s AS language, f.s AS file, m.s AS model, tl.s AS tool,
           h.is_write AS is_write, h.eid AS event_id, mc.s AS machine, br.s AS branch
    FROM hb h
    JOIN strs s ON s.id = h.sid JOIN strs src ON src.id = h.source JOIN strs k ON k.id = h.kind
    LEFT JOIN strs et ON et.id = h.etype LEFT JOIN strs pr ON pr.id = h.project
    LEFT JOIN strs lg ON lg.id = h.language LEFT JOIN strs f ON f.id = h.file
    LEFT JOIN strs m ON m.id = h.model LEFT JOIN strs tl ON tl.id = h.tool
    LEFT JOIN strs mc ON mc.id = h.machine LEFT JOIN strs br ON br.id = h.branch""",
    # scripts and tests may insert strings through the view (ingest writes hb itself); needs the vt_eid
    # function of Database._open
    """CREATE TRIGGER IF NOT EXISTS heartbeats_insert INSTEAD OF INSERT ON heartbeats BEGIN
        INSERT INTO strs(s) SELECT DISTINCT v FROM (
            SELECT NEW.session_id AS v UNION ALL SELECT NEW.source UNION ALL SELECT NEW.kind
            UNION ALL SELECT NEW.etype UNION ALL SELECT NEW.project_root UNION ALL SELECT NEW.language
            UNION ALL SELECT NEW.file UNION ALL SELECT NEW.model UNION ALL SELECT NEW.tool
            UNION ALL SELECT NEW.machine UNION ALL SELECT NEW.branch
        ) WHERE v IS NOT NULL AND v NOT IN (SELECT s FROM strs);
        INSERT INTO hb(id, sid, source, ts, kind, etype, project, language, file, model, tool, is_write, eid,
                       machine, branch)
        VALUES (NEW.id, (SELECT id FROM strs WHERE s = NEW.session_id), (SELECT id FROM strs WHERE s = NEW.source),
                NEW.ts, (SELECT id FROM strs WHERE s = NEW.kind), (SELECT id FROM strs WHERE s = NEW.etype),
                (SELECT id FROM strs WHERE s = NEW.project_root), (SELECT id FROM strs WHERE s = NEW.language),
                (SELECT id FROM strs WHERE s = NEW.file), (SELECT id FROM strs WHERE s = NEW.model),
                (SELECT id FROM strs WHERE s = NEW.tool), COALESCE(NEW.is_write, 0), vt_eid(NEW.event_id),
                (SELECT id FROM strs WHERE s = NEW.machine), (SELECT id FROM strs WHERE s = NEW.branch));
    END""",
)

_DERIVED = re.compile(r"(.+)([#~])(\d{1,4})")


def eid_key(eid):
    """How a client event id is stored: a 64-bit integer instead of its ~35 characters (and as many again
    in the unique index). Retries are deduplicated by it, and the duration engine orders equal timestamps
    by it, so arrival order never matters. The rows ingest derives from one event -- `<id>#<i>` for each
    further file, `<id>~<i>` for generation ticks -- share the event's hash in the high 52 bits and keep
    their number in the low 12: they sort right after the event, as the text ids did. Anything but text
    (NULL, a key already) is returned as it is."""
    if not isinstance(eid, str):
        return eid
    base, low = eid, 0
    m = _DERIVED.fullmatch(eid)
    if m:
        i = int(m[3])
        low = i if m[2] == "#" and 0 < i < 16 else 16 + i if m[2] == "~" and i < 4080 else 0
        if low:
            base = m[1]
    v = int.from_bytes(hashlib.blake2b(base.encode(), digest_size=8).digest(), "big") >> 12 << 12 | low
    return v - (1 << 64) if v >> 63 else v   # SQLite integers are signed


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn: sqlite3.Connection) -> bool:
    """v1 (local collectors) -> v2 (events from clients) -> v3 (event types) -> v4 (no money) -> v5 (usage
    per 15 minutes) -> v6 (compact heartbeats). Keeps all imported history. Runs in one transaction that
    holds the write lock (Database), so of several processes opening the file one migrates. True when
    the file has to be rebuilt: to wipe the data of a dropped column / to give back the old table's space."""
    legacy = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='heartbeats'").fetchone()
    hb = _columns(conn, "heartbeats") if legacy else set()
    fresh_v1 = bool(legacy) and "event_id" not in hb
    if legacy:
        for col, decl in (("event_id", "TEXT"), ("machine", "TEXT"), ("branch", "TEXT")):
            if col not in hb:
                conn.execute(f"ALTER TABLE heartbeats ADD COLUMN {col} {decl}")
    ss = _columns(conn, "sessions")
    for col, decl in (("machine", "TEXT"), ("agent_version", "TEXT"), ("integration", "TEXT"),
                      ("last_event_at", "INTEGER")):
        if col not in ss:
            conn.execute(f"ALTER TABLE sessions ADD COLUMN {col} {decl}")
    if fresh_v1:
        # history imported by the old collectors was all recorded on this machine
        host = socket.gethostname().split(".")[0] or "server"
        conn.execute("UPDATE heartbeats SET machine=? WHERE machine IS NULL", (host,))
        conn.execute("UPDATE sessions SET machine=?, integration='import' WHERE machine IS NULL", (host,))
    if legacy and "etype" not in hb:   # v2 -> v3: heartbeats remember their event type
        conn.execute("ALTER TABLE heartbeats ADD COLUMN etype TEXT")
        backfill_etype(conn)
    rebuild = "cost" in ss
    if rebuild:   # v3 -> v4: money is not tracked (agents reported it for a handful of sessions only)
        conn.execute("ALTER TABLE sessions DROP COLUMN cost")
    if legacy:   # v5 -> v6
        compact_heartbeats(conn)
        rebuild = True
    for stmt in VIEW_SQL:
        conn.execute(stmt)
    row = conn.execute("SELECT value FROM meta WHERE key='usage_backfill'").fetchone()
    if not row:   # v4 -> v5: spread the whole-session counters over the session's own activity
        backfill_usage(conn)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('usage_backfill', '1')")
    return rebuild


def compact_heartbeats(conn: sqlite3.Connection) -> None:
    """v5 -> v6: the strings of the heartbeats move to `strs` (each once), event ids become eid_key(),
    and the old table gives way to the `heartbeats` view. Row ids and values stay as they were."""
    union = " UNION ALL ".join(f"SELECT {v} AS v FROM heartbeats" for v, _ in HB_STRINGS)
    # the most frequent strings get the smallest ids (one byte up to 127, two up to 32767)
    conn.execute(f"INSERT INTO strs(s) SELECT v FROM ({union}) WHERE v IS NOT NULL AND v NOT IN (SELECT s FROM strs) "
                 "GROUP BY v ORDER BY COUNT(*) DESC, v")
    cols = ", ".join(h for _, h in HB_STRINGS)
    ids = ", ".join(f"j{i}.id" for i in range(len(HB_STRINGS)))
    joins = " ".join(f"LEFT JOIN strs j{i} ON j{i}.s = o.{v}" for i, (v, _) in enumerate(HB_STRINGS))
    copy = f"INSERT {{}} INTO hb(id, ts, is_write, eid, {cols}) SELECT o.id, o.ts, o.is_write, {{}}, {ids} FROM heartbeats o {joins}"
    n = conn.execute("SELECT COUNT(*) FROM heartbeats").fetchone()[0]
    conn.execute(copy.format("OR IGNORE", "vt_eid(o.event_id)") + " ORDER BY o.id")
    if conn.execute("SELECT COUNT(*) FROM hb").fetchone()[0] < n:   # two ids with one key (~1 pair in 10^15)
        conn.execute(copy.format("", "NULL") + " WHERE o.id NOT IN (SELECT id FROM hb) ORDER BY o.id")
    conn.execute("DROP TABLE heartbeats")


def backfill_usage(conn: sqlite3.Connection) -> None:
    """Sessions recorded before v5 only have totals. Each total is split over the 15-minute buckets in
    proportion to the session's heartbeats there (sums stay exact); without heartbeats it goes to the start."""
    B = USAGE_BUCKET_MS
    sessions = conn.execute(f"SELECT id, started_at, {', '.join(USAGE_COLS)} FROM sessions "
                            "WHERE id NOT IN (SELECT DISTINCT session_id FROM session_usage)").fetchall()
    rows = []
    for r in sessions:
        totals = [int(v or 0) for v in tuple(r)[2:]]
        if not any(totals):
            continue
        weights = conn.execute(f"SELECT (ts / {B}) * {B} AS b, COUNT(*) FROM heartbeats WHERE session_id=? "
                               "GROUP BY b ORDER BY b", (r[0],)).fetchall()
        if not weights:
            weights = [((int(r[1] or 0) // B) * B, 1)]
        n = sum(w for _, w in weights)
        acc = [0] * len(totals)
        for k, (b, w) in enumerate(weights):
            last = k == len(weights) - 1
            part = [t - a if last else t * w // n for t, a in zip(totals, acc)]
            acc = [a + x for a, x in zip(acc, part)]
            if any(part):
                rows.append((r[0], b, *part))
    conn.executemany(f"INSERT OR IGNORE INTO session_usage(session_id, bucket, {', '.join(USAGE_COLS)}) "
                     f"VALUES ({','.join('?' * (2 + len(USAGE_COLS)))})", rows)


def backfill_etype(conn: sqlite3.Connection) -> None:
    """Event types of live heartbeats stored before v3, recovered from what is left. Imported history
    (no event id) keeps NULL and is classified by kind.

    Per session, in time order: 'user' rows were session starts or prompts (the session counted its
    prompts; the earlier rest are starts), 'assistant' rows ticks (ids ending in ~N), turn ends (the
    next event is a prompt, a session end or nothing) or usage, 'activity' rows from hooks session
    ends, 'tool' rows tools."""
    extra, tick = re.compile(r"#\d+$"), re.compile(r"~\d+$")   # extra rows of multi-file events / ticks
    hooks = {r[0] for r in conn.execute("SELECT id FROM sessions WHERE integration='hook' AND source != 'antigravity'")}
    prompts = {r[0]: r[1] or 0 for r in conn.execute("SELECT id, n_prompts FROM sessions")}
    by_session: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for hid, sid, kind, eid in conn.execute("SELECT id, session_id, kind, event_id FROM heartbeats "
                                            "WHERE etype IS NULL AND event_id IS NOT NULL ORDER BY ts, id"):
        by_session[sid].append((hid, kind, eid))
    updates: list[tuple[str, int]] = []
    for sid, rows in by_session.items():
        users = [eid for _, kind, eid in rows if kind == "user" and not extra.search(eid)]
        starts = set(users[:max(0, len(users) - prompts.get(sid, 0))])
        types: list[str | None] = []
        for _, kind, eid in rows:
            if kind == "user":
                types.append("session_start" if extra.sub("", eid) in starts else "prompt")
            elif kind == "activity":
                types.append("session_end" if sid in hooks else "activity")
            elif kind == "assistant":
                types.append("tick" if tick.search(eid) else None)   # None: usage or turn end, see below
            else:
                types.append("tool")
        nxt = None   # the type of the next row that is not a tick
        for i in range(len(rows) - 1, -1, -1):
            if types[i] is None:
                types[i] = "turn_end" if nxt in (None, "session_start", "prompt", "session_end") else "usage"
            if types[i] != "tick":
                nxt = types[i]
        updates.extend((t, hid) for t, (hid, _, _) in zip(types, rows))
    conn.executemany("UPDATE heartbeats SET etype=? WHERE id=?", updates)


KEEP_IDLE = 2   # connections a database keeps open between uses
CHANGES_KEPT = 5000   # rows of `changes` kept; a process further behind drops its whole stats cache


class Database:
    """Thread-safe wrapper: one writer lock + a small pool of connections.

    `with db.use() as conn:` lends a connection for a block; nested blocks in the same thread get the
    same one. Only KEEP_IDLE connections stay open between uses, so a server with many users and
    many worker threads holds a few file descriptors per database instead of one per thread and
    database (that ran out of the 1024 open files at a few dozen active users). `connect()` outside
    of a block (scripts, tests) gives the thread its own connection, as before."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()   # .lent: the connection of a use() block, .conn: connect()'s
        self._idle: list[sqlite3.Connection] = []
        self._pool_lock = threading.Lock()
        self._closed = False
        self.opened = self.own = 0   # connections opened in total / by connect() outside of use()
        self.write_lock = threading.Lock()
        with self.use() as conn:
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")   # other server processes wait for the migration and find it done
            rebuild = migrate(conn)
            conn.execute(_SET_META, ("schema_version", str(SCHEMA_VERSION)))
            conn.commit()
            if rebuild:   # dropped values / the old table stay in free pages and the WAL until the file is rebuilt
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.create_function("vt_eid", 1, eid_key, deterministic=True)   # inserts through the heartbeats view
        self.opened += 1
        return conn

    @contextmanager
    def use(self) -> Iterator[sqlite3.Connection]:
        mine = getattr(self._local, "lent", None) or getattr(self._local, "conn", None)
        if mine is not None:   # a nested block, or a thread that has its own connection
            yield mine
            return
        with self._pool_lock:
            conn = self._idle.pop() if self._idle else None
        if conn is None:   # never waits: a busy database just gets another connection for a moment
            conn = self._open()
        self._local.lent = conn
        try:
            yield conn
        finally:
            self._local.lent = None
            if conn.in_transaction:   # never hand a half-done transaction to the next user
                conn.rollback()
            with self._pool_lock:
                keep = not self._closed and len(self._idle) < KEEP_IDLE
                if keep:
                    self._idle.append(conn)
            if not keep:
                conn.close()

    def connect(self) -> sqlite3.Connection:
        """The connection of the current `use()` block; outside of one, this thread's own connection,
        open until the thread ends (fine for scripts and tests; server code uses `use()`)."""
        conn = getattr(self._local, "lent", None) or getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._open()
            self.own += 1
        return conn

    def detach(self) -> list[sqlite3.Connection]:
        """No longer needed (the user was evicted from the open set): stop pooling and hand over the
        idle connections to be closed; the ones in use are closed when they come back. The database
        stays usable, just without the pool."""
        with self._pool_lock:
            self._closed, idle, self._idle = True, self._idle, []
        return idle

    def close(self) -> None:
        for conn in self.detach():
            conn.close()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self.use() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.use() as conn:
            conn.execute(_SET_META, (key, value))
            conn.commit()
