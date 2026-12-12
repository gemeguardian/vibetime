"""Several server processes share the databases: stats caches and ingest contexts follow what the other
processes write (the `changes` log); cached segments share their strings; the worker setup."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from fastapi.testclient import TestClient

from vibetime import events as events_mod
from vibetime.api import create_app
from vibetime.api.app import serve_app
from vibetime.config import Config, _persisted_api_key, load_config
from vibetime.db import Database
from vibetime.events import EventIngestor
from vibetime.stats import StatsEngine
from vibetime.timeutil import TimeRange, get_tz

TZ = get_tz("Europe/Moscow")
DAY = date(2026, 10, 1)
MIN = 60_000


def at(h: int, m: int = 0) -> int:
    return int(datetime(2026, 10, 1, h, 0, tzinfo=TZ).timestamp() * 1000) + m * MIN


def cfg_for(tmp_path) -> Config:
    return Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist", max_event_age_days=0)


def process(cfg):
    """What one server process holds for a database: its own connections, caches and contexts."""
    db = Database(cfg.database)
    eng = StatsEngine(cfg, db)
    return db, EventIngestor(cfg, db, on_change=eng.invalidate), eng


def total(eng) -> int:
    return eng.summary(TimeRange("day", DAY, DAY, TZ))["total_seconds"]


_n = 0


def ev(ts, type_="tool", session="a", **kw):
    global _n
    _n += 1
    return {"id": f"m{_n}", "ts": ts, "type": type_, "agent": "opencode", "session": session, **kw}


def test_stats_cache_follows_other_processes(tmp_path):
    cfg = cfg_for(tmp_path)
    _, ing_a, eng_a = process(cfg)
    _, ing_b, eng_b = process(cfg)
    ing_a.ingest([ev(at(10), "prompt"), ev(at(10, 10))])
    assert total(eng_b) == 10 * 60   # B builds and caches the day
    ing_a.ingest([ev(at(10, 20))])   # A writes more: B's cached day is stale ...
    assert total(eng_b) == 20 * 60   # ... and dropped before B reads it again
    ing_b.ingest([ev(at(10, 25))])
    assert total(eng_a) == total(eng_b) == 25 * 60


def test_ingest_context_follows_other_processes(tmp_path):
    cfg = cfg_for(tmp_path)
    db, ing_a, _ = process(cfg)
    _, ing_b, _ = process(cfg)
    ing_a.ingest([ev(at(11), "prompt", session="s", project="/p/one")])
    ing_b.ingest([ev(at(11, 1), session="s", project="/p/two")])
    ing_a.ingest([ev(at(11, 2), session="s")])   # A carried "/p/one": it must notice B's batch
    with db.use() as conn:
        rows = conn.execute("SELECT ts, project_root FROM heartbeats ORDER BY ts").fetchall()
    assert [r[1] for r in rows] == ["/p/one", "/p/two", "/p/two"]


def test_retry_does_not_rewind_context_after_a_change(tmp_path):
    db, ing, _ = process(cfg_for(tmp_path))
    old = ev(at(10), files=["old.go"], project="/old", model="v1", branch="old")
    new = ev(at(10, 1), files=["new.rs"], project="/new", model="v2", branch="new")
    ing.ingest([old, new])
    result = ing.ingest([old, ev(at(10, 2))])
    assert (result["duplicates"], result["accepted"]) == (1, 1)
    with db.use() as conn:
        row = conn.execute("SELECT language, project_root, model, branch FROM heartbeats ORDER BY ts DESC LIMIT 1")
        assert tuple(row.fetchone()) == ("Rust", "/new", "v2", "new")


def test_cold_session_recovers_each_attribute_independently(tmp_path):
    cfg = cfg_for(tmp_path)
    db, ing, _ = process(cfg)
    ing.ingest([ev(at(10), files=["a.go"], project="/repo", model="v1", branch="main"),
                ev(at(10, 1), files=["notes.md"], project="server", model="v2")])
    _, other, _ = process(cfg)
    other.ingest([ev(at(10, 2))])
    with db.use() as conn:
        row = conn.execute("SELECT language, project_root, model, branch FROM heartbeats ORDER BY ts DESC LIMIT 1")
        assert tuple(row.fetchone()) == ("Go", "/repo", "v2", "main")


def test_session_summaries_are_batched_without_mixing_sessions(tmp_path):
    db, ing, _ = process(cfg_for(tmp_path))
    # Straddle the SQL parameter chunk boundary, including a session with no attributes.
    ing.ingest([ev(at(10), session=str(i), project=f"/p/{i}", files=["file.go"]) for i in range(501)]
               + [ev(at(10), session="empty")])
    queries = []
    with db.use() as conn:
        conn.set_trace_callback(queries.append)
        ing.ingest([ev(at(10, 1), session=str(i), project="server", files=["a.rs", "b.rs"]) for i in range(501)])
        conn.set_trace_callback(None)
        rows = conn.execute("SELECT native_id, project_root, languages FROM sessions").fetchall()
    # A warm batch should not read two separate histograms for each of the 501 sessions.
    assert sum(q.startswith("SELECT") for q in queries) < 25
    assert len(rows) == 502
    for sid, project, langs in rows:
        if sid == "empty":
            assert project is None and json.loads(langs) == []
        else:
            assert project == f"/p/{sid}" and json.loads(langs) == ["Rust", "Go"]


def test_a_process_far_behind_drops_its_whole_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(events_mod, "CHANGES_KEPT", 3)
    cfg = cfg_for(tmp_path)
    db, ing_a, _ = process(cfg)
    _, _, eng_b = process(cfg)
    ing_a.ingest([ev(at(9), "prompt"), ev(at(9, 5))])   # change 1
    assert total(eng_b) == 5 * 60
    with db.use() as conn:   # as if hundreds of batches had come in meanwhile
        conn.executemany("INSERT INTO changes(lo, hi) VALUES (0, 0)", [()] * 498)
        conn.commit()
    ing_a.ingest([ev(at(9, 9))])   # change 500: the log is trimmed to the latest 3 rows
    with db.use() as conn:
        assert tuple(conn.execute("SELECT COUNT(*), MIN(rev) FROM changes").fetchone()) == (3, 498)
    floor = eng_b._floor
    assert total(eng_b) == 9 * 60
    assert eng_b._floor > floor   # B missed rows of the log: it dropped everything


def test_cached_segments_share_their_strings(tmp_path):
    cfg = cfg_for(tmp_path)
    _, ing, eng = process(cfg)
    for h in (12, 14):   # two separate pieces of work in one session
        ing.ingest([ev(at(h), "prompt", session="x", project="/p/one"), ev(at(h, 5), session="x")])
    tr = TimeRange("day", DAY, DAY, TZ)
    segs = eng.segments(tr.start_ms, tr.end_ms)
    assert len(segs) == 2
    for f in ("session_id", "source", "project_root", "project"):
        assert getattr(segs[0], f) is getattr(segs[1], f), f


def test_asset_and_cors_headers(tmp_path):
    c = TestClient(create_app(cfg_for(tmp_path)))
    r = c.get("/assets/common.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    r = c.get("/assets/icon-512.png")
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=86400"
    r = c.options("/mcp")
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    r = c.get("/.well-known/oauth-protected-resource")
    assert r.headers["access-control-allow-origin"] == "*"
    assert "mcp-session-id" in r.headers["access-control-expose-headers"]
    r = c.get("/api/v1/health")
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers
    assert "cache-control" not in r.headers


def test_workers_config_and_server_key(tmp_path):
    conf = tmp_path / "c.toml"
    conf.write_text(f'[server]\nworkers = 4\naccess_log = false\n[storage]\ndatabase = "{tmp_path / "vt.db"}"\n')
    cfg = load_config(conf)
    assert cfg.workers == 4 and cfg.access_log is False
    with ThreadPoolExecutor(8) as ex:   # workers starting at once agree on one generated key
        keys = set(ex.map(lambda _: _persisted_api_key(tmp_path / "d"), range(8)))
    assert len(keys) == 1 and next(iter(keys)).startswith("vt_")
    assert _persisted_api_key(tmp_path / "d") in keys


def test_serve_app_is_a_worker_app(tmp_path):
    app = serve_app(cfg_for(tmp_path))
    assert TestClient(app).get("/api/v1/health").status_code == 200


def test_serve_with_worker_processes(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    conf = tmp_path / "c.toml"
    conf.write_text(f'[server]\nport = {port}\nworkers = 2\naccess_log = false\n'
                    f'[storage]\ndatabase = "{tmp_path / "vt.db"}"\ndist_dir = "{tmp_path / "dist"}"\n')
    proc = subprocess.Popen([sys.executable, "-m", "vibetime", "--config", str(conf), "serve"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(150):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=1) as r:
                    assert r.status == 200
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("the server did not start")
    finally:
        proc.terminate()
        out = proc.communicate(timeout=20)[0].decode()
    assert out.count("Started server process") == 2, out
