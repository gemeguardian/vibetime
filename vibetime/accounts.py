"""Accounts: users (GitHub login), tokens (devices, API keys, MCP, OAuth), browser sessions, device codes.

Only SHA-256 hashes of secrets are stored. Everything lives in a small separate SQLite file (auth.db);
every user's activity has its own database (the first user, the owner, keeps the original one).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path

DAY = 86_400_000
SESSION_IDLE = 30 * DAY
SESSION_MAX = 365 * DAY
DEVICE_CODE_TTL = 15 * 60_000
DEVICE_INTERVAL = 5
ENROLL_TTL = 60 * 60_000
OAUTH_CODE_TTL = 10 * 60_000
OAUTH_ACCESS_TTL = 60 * 60_000
OAUTH_REFRESH_TTL = 60 * DAY
LOGIN_STATE_TTL = 10 * 60_000
TOUCH_EVERY = 60_000

PREFIX = {"device": "vtd_", "api": "vta_", "mcp": "vtm_", "oauth": "vto_", "refresh": "vtr_",
          "enroll": "vte_", "session": "vts_", "device_code": "vtc_", "oauth_code": "vtk_"}
SCOPES = {
    "legacy": {"read", "ingest", "mcp", "account"},
    "session": {"read", "account"},
    "device": {"read", "ingest"},
    "api": {"read"},
    "mcp": {"mcp", "read", "ingest"},
    "oauth": {"mcp", "read", "ingest"},
    "public": {"read"},
}
USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    github_id     INTEGER UNIQUE,
    login         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT,
    avatar_url    TEXT,
    db            TEXT NOT NULL DEFAULT '',     -- '' = the main database (owner), else relative to data dir
    is_admin      INTEGER NOT NULL DEFAULT 0,
    timezone      TEXT,
    public        INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    last_login_at INTEGER,
    disabled      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tokens (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL,
    kind         TEXT NOT NULL,                 -- device | api | mcp | oauth | refresh | enroll
    hash         TEXT NOT NULL UNIQUE,
    hint         TEXT,
    name         TEXT,
    scopes       TEXT NOT NULL,
    client_id    TEXT,
    parent_id    INTEGER,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER,
    last_used_at INTEGER,
    last_ip      TEXT,
    revoked_at   INTEGER,
    meta         TEXT
);
CREATE INDEX IF NOT EXISTS tokens_user ON tokens(user_id, kind);
CREATE INDEX IF NOT EXISTS tokens_parent ON tokens(parent_id);
CREATE TABLE IF NOT EXISTS web_sessions (
    id           INTEGER PRIMARY KEY,
    hash         TEXT NOT NULL UNIQUE,
    user_id      INTEGER NOT NULL,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    ip           TEXT,
    ua           TEXT,
    method       TEXT
);
CREATE TABLE IF NOT EXISTS device_codes (
    hash       TEXT PRIMARY KEY,
    user_code  TEXT NOT NULL UNIQUE,
    machine    TEXT,
    os         TEXT,
    version    TEXT,
    ip         TEXT,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    user_id    INTEGER,
    status     TEXT NOT NULL DEFAULT 'pending',   -- pending | approved | denied | done
    polled_at  INTEGER
);
CREATE TABLE IF NOT EXISTS login_states (
    state      TEXT PRIMARY KEY,
    verifier   TEXT NOT NULL,
    next       TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id     TEXT PRIMARY KEY,
    secret_hash   TEXT,
    name          TEXT,
    redirect_uris TEXT NOT NULL,
    created_at    INTEGER NOT NULL,
    meta          TEXT
);
CREATE TABLE IF NOT EXISTS oauth_codes (
    hash         TEXT PRIMARY KEY,
    client_id    TEXT NOT NULL,
    user_id      INTEGER NOT NULL,
    redirect_uri TEXT NOT NULL,
    challenge    TEXT NOT NULL,
    scope        TEXT,
    resource     TEXT,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER NOT NULL,
    used         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def sha(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_secret(kind: str) -> str:
    return PREFIX[kind] + secrets.token_urlsafe(32)


def hint(secret: str) -> str:
    return secret[:4] + "…" + secret[-4:]


@dataclass
class Principal:
    user: dict
    kind: str                       # legacy | session | device | api | mcp | oauth | public
    scopes: frozenset = field(default_factory=frozenset)
    token_id: int | None = None
    session_id: int | None = None
    session_hash: str | None = None

    @property
    def public(self) -> bool:
        return self.kind == "public"

    @property
    def uid(self) -> int:
        return self.user["id"]

    def can(self, scope: str) -> bool:
        return scope in self.scopes


class Limiter:
    """In-memory sliding window rate limiter."""

    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str, limit: int, window_s: float, add: bool = True) -> bool:
        """True when the call is allowed (and counts it unless add=False)."""
        t = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] < t - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            if add:
                q.append(t)
            if len(self.hits) > 50_000:
                for k in [k for k, v in self.hits.items() if not v][:10_000]:
                    del self.hits[k]
            return True

    def blocked(self, key: str, limit: int, window_s: float) -> bool:
        return not self.check(key, limit, window_s, add=False)


class Accounts:
    def __init__(self, path: Path, owner_login: str = "owner"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.lock = threading.Lock()
        c = self.conn()
        c.executescript(SCHEMA)
        if not c.execute("SELECT 1 FROM users WHERE id=1").fetchone():
            c.execute("INSERT INTO users(id, login, db, is_admin, created_at) VALUES(1, ?, '', 1, ?)",
                      (owner_login or "owner", now_ms()))
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            for attempt in range(50):
                # Switching to WAL needs a moment of exclusive access; workers
                # starting together can briefly collide here despite timeout.
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError:
                    if attempt == 49:
                        raise
                    time.sleep(0.1)
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = c
        return c

    def q(self, sql: str, args=()) -> list[dict]:
        return [dict(r) for r in self.conn().execute(sql, args)]

    def one(self, sql: str, args=()) -> dict | None:
        r = self.conn().execute(sql, args).fetchone()
        return dict(r) if r else None

    def x(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn().execute(sql, args)

    # ------------------------------------------------------------ users
    def user(self, uid: int) -> dict | None:
        return self.one("SELECT * FROM users WHERE id=?", (uid,))

    def owner(self) -> dict:
        return self.user(1)

    def by_login(self, login: str) -> dict | None:
        return self.one("SELECT * FROM users WHERE login=?", (login,))

    def by_github(self, gid: int) -> dict | None:
        return self.one("SELECT * FROM users WHERE github_id=?", (gid,))

    def users(self) -> list[dict]:
        return self.q("SELECT * FROM users ORDER BY id")

    def _free_login(self, login: str, uid: int | None = None) -> str:
        base, n = login, 1
        while True:
            u = self.by_login(login)
            if not u or u["id"] == uid:
                return login
            n += 1
            login = f"{base}-{n}"

    def create_user(self, gh: dict) -> dict:
        login = self._free_login(gh["login"])
        with self.lock:
            cur = self.conn().execute(
                "INSERT INTO users(github_id, login, name, avatar_url, created_at) VALUES(?,?,?,?,?)",
                (gh["id"], login, gh.get("name"), gh.get("avatar_url"), now_ms()))
            uid = cur.lastrowid
            self.conn().execute("UPDATE users SET db=? WHERE id=?", (f"users/{uid}.db", uid))
        return self.user(uid)

    def link_github(self, uid: int, gh: dict) -> dict:
        """Attach (or refresh) the GitHub identity of a user; the login follows GitHub."""
        login = self._free_login(gh["login"], uid)
        self.x("UPDATE users SET github_id=?, login=?, name=?, avatar_url=?, last_login_at=? WHERE id=?",
               (gh["id"], login, gh.get("name"), gh.get("avatar_url"), now_ms(), uid))
        return self.user(uid)

    def update_user(self, uid: int, **fields) -> dict:
        allowed = {k: v for k, v in fields.items() if k in ("timezone", "public", "disabled", "name", "login")}
        if allowed:
            sets = ", ".join(f"{k}=?" for k in allowed)
            self.x(f"UPDATE users SET {sets} WHERE id=?", (*allowed.values(), uid))
        return self.user(uid)

    def delete_user(self, uid: int) -> None:
        with self.lock:
            c = self.conn()
            for sql in ("DELETE FROM tokens WHERE user_id=?", "DELETE FROM web_sessions WHERE user_id=?",
                        "DELETE FROM device_codes WHERE user_id=?", "DELETE FROM oauth_codes WHERE user_id=?",
                        "DELETE FROM users WHERE id=?"):
                c.execute(sql, (uid,))

    # ------------------------------------------------------------ tokens
    def issue(self, uid: int, kind: str, name: str | None = None, scopes: set[str] | None = None,
              client_id: str | None = None, parent_id: int | None = None, ttl_ms: int | None = None,
              meta: dict | None = None) -> tuple[str, int]:
        secret = new_secret(kind)
        t = now_ms()
        cur = self.x(
            "INSERT INTO tokens(user_id, kind, hash, hint, name, scopes, client_id, parent_id, created_at, "
            "expires_at, meta) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (uid, kind, sha(secret), hint(secret), (name or "")[:80] or None,
             " ".join(sorted(scopes if scopes is not None else SCOPES.get(kind, set()))), client_id, parent_id,
             t, t + ttl_ms if ttl_ms else None, json.dumps(meta) if meta else None))
        return secret, cur.lastrowid

    def token(self, secret: str, kinds: tuple[str, ...] | None = None) -> dict | None:
        """A live token row by its secret (not revoked/expired, parent grant alive), else None."""
        if not secret or len(secret) > 300:
            return None
        row = self.one("SELECT * FROM tokens WHERE hash=?", (sha(secret),))
        if not row or row["revoked_at"] or (kinds and row["kind"] not in kinds):
            return None
        if row["expires_at"] and row["expires_at"] < now_ms():
            return None
        if row["parent_id"]:
            parent = self.one("SELECT revoked_at FROM tokens WHERE id=?", (row["parent_id"],))
            if not parent or parent["revoked_at"]:
                return None
        return row

    def touch_token(self, row: dict, ip: str | None) -> None:
        t = now_ms()
        if not row["last_used_at"] or t - row["last_used_at"] > TOUCH_EVERY or row["last_ip"] != ip:
            self.x("UPDATE tokens SET last_used_at=?, last_ip=? WHERE id=?", (t, ip, row["id"]))
            if row["parent_id"]:
                self.x("UPDATE tokens SET last_used_at=?, last_ip=? WHERE id=?", (t, ip, row["parent_id"]))

    def tokens(self, uid: int) -> list[dict]:
        return self.q("SELECT * FROM tokens WHERE user_id=? AND revoked_at IS NULL AND kind != 'oauth' "
                      "AND (expires_at IS NULL OR expires_at > ?) ORDER BY created_at DESC", (uid, now_ms()))

    def revoke(self, uid: int, token_id: int) -> bool:
        cur = self.x("UPDATE tokens SET revoked_at=? WHERE (id=? OR parent_id=?) AND user_id=? "
                     "AND revoked_at IS NULL", (now_ms(), token_id, token_id, uid))
        return cur.rowcount > 0

    def principal_for_token(self, row: dict) -> Principal | None:
        user = self.user(row["user_id"])
        if not user or user["disabled"]:
            return None
        return Principal(user, row["kind"], frozenset(row["scopes"].split()), token_id=row["id"])

    # ------------------------------------------------------------ browser sessions
    def create_session(self, uid: int, ip: str | None, ua: str | None, method: str) -> str:
        secret = new_secret("session")
        t = now_ms()
        self.x("INSERT INTO web_sessions(hash, user_id, created_at, expires_at, last_seen_at, ip, ua, method) "
               "VALUES(?,?,?,?,?,?,?,?)", (sha(secret), uid, t, t + SESSION_IDLE, t, ip, (ua or "")[:300], method))
        self.x("UPDATE users SET last_login_at=? WHERE id=?", (t, uid))
        return secret

    def session(self, secret: str, ip: str | None = None) -> Principal | None:
        if not secret or len(secret) > 300:
            return None
        h = sha(secret)
        row = self.one("SELECT * FROM web_sessions WHERE hash=?", (h,))
        t = now_ms()
        if not row or row["expires_at"] < t:
            return None
        user = self.user(row["user_id"])
        if not user or user["disabled"]:
            return None
        if t - row["last_seen_at"] > TOUCH_EVERY:
            self.x("UPDATE web_sessions SET last_seen_at=?, expires_at=?, ip=? WHERE id=?",
                   (t, min(row["created_at"] + SESSION_MAX, t + SESSION_IDLE), ip or row["ip"], row["id"]))
        return Principal(user, "session", frozenset(SCOPES["session"]), session_id=row["id"], session_hash=h)

    def sessions(self, uid: int) -> list[dict]:
        return self.q("SELECT id, created_at, expires_at, last_seen_at, ip, ua, method FROM web_sessions "
                      "WHERE user_id=? AND expires_at > ? ORDER BY last_seen_at DESC", (uid, now_ms()))

    def end_session(self, uid: int, session_id: int) -> bool:
        return self.x("DELETE FROM web_sessions WHERE id=? AND user_id=?", (session_id, uid)).rowcount > 0

    def end_other_sessions(self, uid: int, keep_id: int | None) -> int:
        return self.x("DELETE FROM web_sessions WHERE user_id=? AND id IS NOT ?", (uid, keep_id)).rowcount

    def csrf(self, p: Principal, purpose: str) -> str:
        return hmac.new((p.session_hash or "").encode(), purpose.encode(), hashlib.sha256).hexdigest()[:32]

    # ------------------------------------------------------------ GitHub login state
    def new_login_state(self, next_url: str | None) -> tuple[str, str]:
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        t = now_ms()
        self.x("DELETE FROM login_states WHERE created_at < ?", (t - LOGIN_STATE_TTL,))
        self.x("INSERT INTO login_states(state, verifier, next, created_at) VALUES(?,?,?,?)",
               (state, verifier, next_url, t))
        return state, verifier

    def pop_login_state(self, state: str) -> dict | None:
        row = self.one("SELECT * FROM login_states WHERE state=?", (state or "",))
        if not row:
            return None
        self.x("DELETE FROM login_states WHERE state=?", (state,))
        return row if row["created_at"] > now_ms() - LOGIN_STATE_TTL else None

    # ------------------------------------------------------------ device flow
    def new_device_code(self, machine: str | None, os_: str | None, version: str | None,
                        ip: str | None) -> tuple[str, str]:
        t = now_ms()
        self.x("DELETE FROM device_codes WHERE expires_at < ?", (t - DAY,))
        secret = new_secret("device_code")
        while True:
            raw = "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(8))
            user_code = f"{raw[:4]}-{raw[4:]}"
            if not self.one("SELECT 1 FROM device_codes WHERE user_code=?", (user_code,)):
                break
        self.x("INSERT INTO device_codes(hash, user_code, machine, os, version, ip, created_at, expires_at) "
               "VALUES(?,?,?,?,?,?,?,?)", (sha(secret), user_code, (machine or "")[:80] or None,
                                          (os_ or "")[:40] or None, (version or "")[:40] or None, ip, t,
                                          t + DEVICE_CODE_TTL))
        return secret, user_code

    @staticmethod
    def norm_user_code(code: str | None) -> str:
        raw = "".join(ch for ch in (code or "").upper() if ch.isalnum())
        return f"{raw[:4]}-{raw[4:8]}" if len(raw) == 8 else raw

    def device_by_user_code(self, code: str | None) -> dict | None:
        row = self.one("SELECT * FROM device_codes WHERE user_code=?", (self.norm_user_code(code),))
        if not row or row["expires_at"] < now_ms():
            return None
        return row

    def decide_device(self, user_code: str, uid: int, approve: bool) -> bool:
        cur = self.x("UPDATE device_codes SET status=?, user_id=? WHERE user_code=? AND status='pending' "
                     "AND expires_at > ?", ("approved" if approve else "denied", uid,
                                            self.norm_user_code(user_code), now_ms()))
        return cur.rowcount > 0

    def poll_device(self, device_code: str) -> tuple[str, dict | None]:
        """-> (error or 'ok', {token, user} on ok)."""
        h = sha(device_code or "")
        row = self.one("SELECT * FROM device_codes WHERE hash=?", (h,))
        t = now_ms()
        if not row or row["status"] == "done":
            return "invalid_grant", None
        if row["expires_at"] < t:
            return "expired_token", None
        if row["status"] == "denied":
            return "access_denied", None
        if row["status"] == "pending":
            fast = row["polled_at"] and t - row["polled_at"] < (DEVICE_INTERVAL - 1) * 1000
            self.x("UPDATE device_codes SET polled_at=? WHERE hash=?", (t, h))
            return ("slow_down" if fast else "authorization_pending"), None
        cur = self.x("UPDATE device_codes SET status='done' WHERE hash=? AND status='approved'", (h,))
        if cur.rowcount != 1:
            return "invalid_grant", None
        secret, tid = self.issue(row["user_id"], "device", name=row["machine"],
                                 meta={"os": row["os"], "version": row["version"], "via": "login"})
        return "ok", {"token": secret, "token_id": tid, "user": self.user(row["user_id"])}

    def enroll(self, code: str, machine: str | None, os_: str | None, version: str | None) -> dict | None:
        row = self.token(code, ("enroll",))
        if not row:
            return None
        cur = self.x("UPDATE tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now_ms(), row["id"]))
        if cur.rowcount != 1:
            return None
        user = self.user(row["user_id"])
        if not user or user["disabled"]:
            return None
        secret, tid = self.issue(user["id"], "device", name=machine,
                                 meta={"os": os_, "version": version, "via": "install"})
        return {"token": secret, "token_id": tid, "user": user}

    # ------------------------------------------------------------ OAuth (remote MCP)
    def register_client(self, name: str | None, redirect_uris: list[str], confidential: bool,
                        meta: dict) -> tuple[str, str | None]:
        client_id = "vtcl_" + secrets.token_urlsafe(16)
        secret = ("vtcs_" + secrets.token_urlsafe(32)) if confidential else None
        self.x("INSERT INTO oauth_clients(client_id, secret_hash, name, redirect_uris, created_at, meta) "
               "VALUES(?,?,?,?,?,?)", (client_id, sha(secret) if secret else None, (name or "")[:100] or None,
                                      json.dumps(redirect_uris), now_ms(), json.dumps(meta)))
        return client_id, secret

    def oauth_client(self, client_id: str | None) -> dict | None:
        row = self.one("SELECT * FROM oauth_clients WHERE client_id=?", (client_id or "",))
        if row:
            row["redirect_uris"] = json.loads(row["redirect_uris"])
        return row

    def new_oauth_code(self, client_id: str, uid: int, redirect_uri: str, challenge: str, scope: str,
                       resource: str | None) -> str:
        code = new_secret("oauth_code")
        t = now_ms()
        self.x("DELETE FROM oauth_codes WHERE expires_at < ?", (t - DAY,))
        self.x("INSERT INTO oauth_codes(hash, client_id, user_id, redirect_uri, challenge, scope, resource, "
               "created_at, expires_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (sha(code), client_id, uid, redirect_uri, challenge, scope, resource, t, t + OAUTH_CODE_TTL))
        return code

    def use_oauth_code(self, code: str) -> dict | None:
        h = sha(code or "")
        row = self.one("SELECT * FROM oauth_codes WHERE hash=?", (h,))
        if not row:
            return None
        if row["used"]:   # replay: kill whatever the first exchange produced
            self.x("UPDATE tokens SET revoked_at=? WHERE client_id=? AND user_id=? AND created_at >= ? "
                   "AND revoked_at IS NULL", (now_ms(), row["client_id"], row["user_id"], row["created_at"]))
            return None
        cur = self.x("UPDATE oauth_codes SET used=1 WHERE hash=? AND used=0", (h,))
        if cur.rowcount != 1 or row["expires_at"] < now_ms():
            return None
        return row

    def oauth_grant(self, uid: int, client: dict, scope: str) -> dict:
        refresh, rid = self.issue(uid, "refresh", name=client.get("name") or "MCP app", scopes=set(scope.split()),
                                  client_id=client["client_id"], ttl_ms=OAUTH_REFRESH_TTL)
        access, _ = self.issue(uid, "oauth", name=client.get("name"), scopes=set(scope.split()),
                               client_id=client["client_id"], parent_id=rid, ttl_ms=OAUTH_ACCESS_TTL)
        return {"access_token": access, "token_type": "Bearer", "expires_in": OAUTH_ACCESS_TTL // 1000,
                "refresh_token": refresh, "scope": scope}

    def oauth_refresh(self, refresh: str, client_id: str) -> dict | None:
        row = self.token(refresh, ("refresh",))
        if not row or row["client_id"] != client_id:
            return None
        user = self.user(row["user_id"])
        if not user or user["disabled"]:
            return None
        new_refresh = new_secret("refresh")
        t = now_ms()
        cur = self.x("UPDATE tokens SET hash=?, hint=?, expires_at=?, last_used_at=? WHERE id=? AND hash=?",
                     (sha(new_refresh), hint(new_refresh), t + OAUTH_REFRESH_TTL, t, row["id"], sha(refresh)))
        if cur.rowcount != 1:
            return None
        self.x("DELETE FROM tokens WHERE parent_id=? AND kind='oauth' AND expires_at < ?", (row["id"], t))
        access, _ = self.issue(row["user_id"], "oauth", name=row["name"], scopes=set(row["scopes"].split()),
                               client_id=client_id, parent_id=row["id"], ttl_ms=OAUTH_ACCESS_TTL)
        return {"access_token": access, "token_type": "Bearer", "expires_in": OAUTH_ACCESS_TTL // 1000,
                "refresh_token": new_refresh, "scope": row["scopes"]}

    def revoke_secret(self, secret: str) -> None:
        row = self.one("SELECT id, user_id, kind FROM tokens WHERE hash=?", (sha(secret or ""),))
        if row and row["kind"] in ("oauth", "refresh"):
            self.revoke(row["user_id"], row["id"])
