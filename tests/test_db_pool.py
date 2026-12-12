"""Per-user databases lend pooled connections: a few file descriptors per database, whatever the threads."""
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from vibetime import tenants as tenants_mod
from vibetime.accounts import Accounts
from vibetime.api import create_app
from vibetime.config import Config
from vibetime.db import KEEP_IDLE, Database


def test_use_is_reentrant_and_keeps_few_connections(tmp_path):
    db = Database(tmp_path / "a.db")
    with db.use() as a:
        with db.use() as b:
            assert a is b
        assert db.connect() is a   # helpers that still call connect() get the lent connection
    together = threading.Barrier(12)

    def work(_):
        with db.use() as conn:
            together.wait(timeout=10)   # 12 threads hold a connection at the same time
            assert conn.execute("SELECT COUNT(*) FROM heartbeats").fetchone()[0] == 0
            return conn

    with ThreadPoolExecutor(12) as ex:
        used = set(ex.map(work, range(12)))
    assert len(used) == 12
    assert len(db._idle) == KEEP_IDLE and db.opened >= 12 and db.own == 0
    for conn in used.difference(db._idle):
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
    # SQLite can retain the main file descriptors for POSIX locks until the last
    # connection closes. Count only this database's handles, not unrelated tests'.
    db.close()
    if os.path.isdir("/proc/self/fd"):
        files = {str(db.path.resolve()) + suffix for suffix in ("", "-wal", "-shm")}
        for fd in os.listdir("/proc/self/fd"):
            assert os.path.realpath(f"/proc/self/fd/{fd}") not in files


def test_half_done_transaction_is_rolled_back(tmp_path):
    db = Database(tmp_path / "a.db")
    with db.use() as conn:
        conn.execute("INSERT INTO meta(key, value) VALUES('x', '1')")   # no commit
    assert db.get_meta("x") is None
    db.set_meta("x", "2")
    assert db.get_meta("x") == "2"


def test_close_keeps_the_database_usable(tmp_path):
    db = Database(tmp_path / "a.db")
    db.close()
    assert db._idle == []
    with db.use() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    assert db._idle == []   # not pooled any more


def test_reopening_current_database_does_not_rewrite_metadata(tmp_path):
    path = tmp_path / "a.db"
    original = Database(path)
    original.set_meta("setting", "a")
    original.close()
    reopened = Database(path)
    reopened.set_meta("setting", "a")
    with reopened.use() as conn:
        assert conn.total_changes == 0
    reopened.set_meta("setting", "b")
    assert reopened.get_meta("setting") == "b"


def test_timezone_change_refreshes_the_whole_tenant_and_recency(tmp_path, monkeypatch):
    monkeypatch.setattr(tenants_mod, "MAX_OPEN", 2)
    tenants = tenants_mod.Tenants(Config(database=tmp_path / "vt.db"))
    user = {"id": 1, "db": "first.db", "timezone": "UTC"}
    first = tenants.get(user)
    tenants.get({"id": 2, "db": "second.db"})
    assert tenants.get({**user, "timezone": "Asia/Tokyo"}) is first
    assert first.cfg is first.engine.cfg is first.ingestor.cfg
    assert first.cfg.timezone == "Asia/Tokyo"
    tenants.get({"id": 3, "db": "third.db"})
    assert list(tenants.open) == [1, 3]


def test_server_lends_connections_and_closes_evicted_users(tmp_path, monkeypatch):
    monkeypatch.setattr(tenants_mod, "MAX_OPEN", 3)
    built = []
    orig = tenants_mod.Tenants._build
    monkeypatch.setattr(tenants_mod.Tenants, "_build", lambda self, user: built.append(orig(self, user)) or built[-1])
    cfg = Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist")
    app = create_app(cfg)
    acc = Accounts(cfg.auth_db_path)
    tokens = []
    for i in range(6):
        u = acc.create_user({"id": 1000 + i, "login": f"user{i}"})
        tokens.append(acc.issue(u["id"], "device")[0])
    now = int(time.time() * 1000)
    c = TestClient(app)
    for _ in range(2):
        for tok in tokens + ["k"]:
            h = {"Authorization": "Bearer " + tok}
            sid = uuid.uuid4().hex
            evs = [{"id": uuid.uuid4().hex, "ts": now - 60_000 * (5 - i), "agent": "claude-code", "session": sid,
                    "type": "prompt" if i == 0 else "tool", "project": "/home/me/p", "tool": "Edit"} for i in range(6)]
            assert c.post("/api/v1/events", json={"events": evs}, headers=h).json()["accepted"] == 6
            for path in ("/api/v1/stats?range=today", "/api/v1/calendar?range=last_30_days", "/api/v1/status",
                         "/api/v1/sessions?range=today", f"/api/v1/sessions/claude-code:{sid}"):
                assert c.get(path, headers=h).status_code == 200, path
    st = app.state.vt
    assert len(st.tenants.open) == 3
    assert all(t.db.own == 0 for t in built)   # no server path kept a connection per thread
    open_ids = {id(t) for t in [*st.tenants.open.values(), *st.tenants.pinned.values()]}
    evicted = [t for t in built if id(t) not in open_ids]
    assert evicted and all(t.db._closed and not t.db._idle for t in evicted)
    closer = st.tenants._closer
    assert closer is not None and closer.is_alive() and closer.daemon
    st.tenants._closing.put([])   # a marker behind the evicted connections: once taken, they are closed
    for _ in range(200):
        if st.tenants._closing.empty():
            break
        time.sleep(0.01)
    assert st.tenants._closing.empty()
