from __future__ import annotations

import gzip
import json
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from vibetime.agents import normalize_model
from vibetime.api import create_app
from vibetime.config import Config
from vibetime.db import Database
from vibetime.events import EventIngestor
from vibetime.languages import language_for_command, language_for_path
from vibetime.projects import SERVER_PROJECT, project_root_for_path
from vibetime.stats import StatsEngine
from vibetime.timeutil import TimeRange, get_tz, humanize, resolve_range

TZ = get_tz("Europe/Moscow")
DAY = date(2026, 10, 1)
MIN = 60_000
H = {"Authorization": "Bearer test-key"}


def at(h: int, m: int = 0) -> int:
    return int(datetime(2026, 10, 1, h, 0, tzinfo=TZ).timestamp() * 1000) + m * MIN


@pytest.fixture
def env(tmp_path):
    # fixed-date fixtures on a real clock: no ingest window (test_abuse covers it)
    cfg = Config(database=tmp_path / "vt.db", api_key="test-key", dist_dir=tmp_path / "dist", max_event_age_days=0)
    db = Database(cfg.database)
    eng = StatsEngine(cfg, db)
    return cfg, db, EventIngestor(cfg, db, on_change=eng.invalidate), eng


_n = 0


def ev(ts, type_="tool", agent="opencode", session="a", **kw):
    global _n
    _n += 1
    return {"id": kw.pop("id", f"e{_n}"), "ts": ts, "type": type_, "agent": agent, "session": session, **kw}


def day(eng):
    return eng.summary(TimeRange("day", DAY, DAY, TZ))


# ----------------------------------------------------------------- detection
def test_languages():
    assert language_for_path("/opt/x/main.rs") == "Rust"
    assert language_for_path("src/a.cpp") == "C++"
    assert language_for_path("/root/Dockerfile") == "Docker"
    assert language_for_path("/root/go.mod") == "Go"
    assert language_for_path("/root/README") is None
    assert language_for_command("cd /x && cargo build --release") == "Rust"
    assert language_for_command("go test ./...") == "Go"
    assert language_for_command("ls -la") is None


def test_projects():
    assert project_root_for_path("/etc/nginx/nginx.conf") == SERVER_PROJECT
    assert project_root_for_path("/root/notes.md") is None
    assert project_root_for_path("/opt/Goroku/goroku/utils/entity.go") == "/opt/Goroku"


def test_normalize_model():
    assert normalize_model("antigravity/gemini-3.8-flash-high") == "gemini-3.8-flash-high"
    assert normalize_model("auto") is None
    assert normalize_model("<synthetic>") is None
    assert normalize_model("claude-opus-4-5") == "claude-opus-4-5"
    assert normalize_model("__default__duo_agent_platform_agentic_chat") is None


def test_humanize_and_ranges():
    assert humanize(38040) == "10 hrs 34 mins"
    assert humanize(38040, "ru") == "10 часов 34 минуты"
    assert humanize(3660, "ru") == "1 час 1 минута"
    assert resolve_range("last_7_days", TZ).days == 7


# ----------------------------------------------------------------- events -> time
def test_gaps_and_timeout(env):
    cfg, db, ing, eng = env
    ing.ingest([ev(at(10), "prompt"), ev(at(10, 10), files=[{"path": "/opt/A/a.rs", "project": "/opt/A"}]),
                ev(at(10, 20), "turn_end"),
                ev(at(12), "prompt", files=["/opt/A/b.go"]), ev(at(12, 5), "turn_end")])
    s = day(eng)
    assert s["total_seconds"] == 25 * 60  # 20 + 5 min, the 100 min gap is a break
    langs = {x["name"]: x["total_seconds"] for x in s["languages"]}
    # the prompt before the first file is back-filled with Rust; the 12:00 prompt has its own file
    assert langs == {"Rust": 1200.0, "Go": 300.0}
    assert {x["name"] for x in s["projects"]} == {"A"}
    assert eng.summary(TimeRange("day", DAY, DAY, TZ), timeout_ms=5 * MIN)["total_seconds"] == 5 * 60


def test_dedupe_and_retries(env):
    cfg, db, ing, eng = env
    batch = [ev(at(10), "prompt", id="x1"), ev(at(10, 5), id="x2", files=["/opt/A/a.py", "/opt/A/b.py"])]
    r1 = ing.ingest(batch, {"machine": "laptop", "version": "0.2.0"})
    r2 = ing.ingest(batch, {"machine": "laptop"})
    assert (r1["accepted"], r1["duplicates"]) == (2, 0)
    assert (r2["accepted"], r2["duplicates"]) == (0, 2)
    n = db.connect().execute("SELECT COUNT(*) FROM heartbeats").fetchone()[0]
    assert n == 3  # prompt + one heartbeat per file
    row = db.connect().execute("SELECT n_prompts, n_tools, machine FROM sessions").fetchone()
    assert tuple(row) == (1, 1, "laptop")
    assert day(eng)["total_seconds"] == 5 * 60


def test_turn_duration_is_filled(env):
    cfg, db, ing, eng = env
    # one prompt, then the agent works 20 minutes without other events: still counts
    ing.ingest([ev(at(10), "prompt", model="claude-sonnet-4-5"),
                ev(at(10, 20), "turn_end", duration_ms=20 * MIN,
                   tokens={"input": 100, "output": 50, "cache_read": 1000})])
    s = day(eng)
    assert s["total_seconds"] == 20 * 60
    assert s["models"][0]["name"] == "claude-sonnet-4.5"
    act = {x["name"] for x in s["activity"]}
    assert "generating" in act
    row = db.connect().execute("SELECT tokens_input, tokens_output, tokens_cache_read, n_responses FROM sessions").fetchone()
    assert tuple(row) == (100, 50, 1000, 1)
    # a turn longer than max_turn_minutes (waiting for a permission prompt) is not filled
    ing.ingest([ev(at(14), "prompt", session="b"),
                ev(at(15, 30), "turn_end", session="b", duration_ms=90 * MIN)])
    assert day(eng)["total_seconds"] == 20 * 60


def test_parallel_sessions_and_machines(env):
    cfg, db, ing, eng = env
    ing.ingest([ev(at(10, m), session="a", files=["/opt/A/x.rs"]) for m in range(0, 31, 5)],
               {"machine": "server"})
    ing.ingest([ev(at(10, m), agent="claude-code", session="b", files=["/opt/B/y.go"]) for m in range(2, 33, 5)],
               {"machine": "laptop"})
    s = day(eng)
    assert s["total_seconds"] == 32 * 60
    assert sum(a["total_seconds"] for a in s["agents"]) == s["total_seconds"]
    assert {m["name"] for m in s["machines"]} == {"server", "laptop"}
    only = eng.summary(TimeRange("day", DAY, DAY, TZ), machine="laptop")
    assert {a["name"] for a in only["agents"]} == {"claude-code"}


def test_midnight_split(env):
    cfg, db, ing, eng = env
    ing.ingest([ev(at(23, 55), "prompt"), ev(at(23, 55) + 10 * MIN, "turn_end")])
    days = eng.daily(TimeRange("2d", DAY, date(2026, 10, 2), TZ))
    assert [d["total_seconds"] for d in days] == [300.0, 300.0]


def test_bad_events_are_skipped(env):
    cfg, db, ing, eng = env
    r = ing.ingest([{"id": "z", "ts": "nope", "agent": "x"}, {"id": "y", "ts": 5, "agent": "x"},
                    ev(at(10), "weird-type")])
    assert (r["accepted"], r["skipped"]) == (1, 2)


# ----------------------------------------------------------------- api
def test_api(env):
    cfg, db, ing, eng = env
    client = TestClient(create_app(cfg))
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/stats").status_code == 401
    assert client.get("/api/v1/ping", headers=H).json()["ok"] is True
    events = [ev(at(10, m), files=[{"path": "/opt/A/x.rs", "project": "/opt/A"}], is_write=True,
                 tool="edit", integration="plugin", cost=0.5) for m in range(0, 61, 5)]   # old clients: ignored
    r = client.post("/api/v1/events", headers=H,
                    json={"client": {"machine": "makey", "version": "0.2.0", "os": "linux"}, "events": events})
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] == 13
    r = client.get("/api/v1/stats", params={"start": "2026-10-01", "end": "2026-10-01"}, headers=H)
    body = r.json()
    assert body["total_seconds"] == 3600 and body["languages"][0]["name"] == "Rust"
    assert body["machines"][0]["name"] == "makey"
    assert body["human_readable"].startswith("Vibecoded")
    assert {"tokens", "prompts", "tool_calls"} <= set(body["totals"]) and "cost" not in body["totals"]
    r = client.get("/api/v1/durations", params={"date": "2026-10-01"}, headers=H)
    assert r.json()["data"][0]["total_seconds"] == 3600
    r = client.get("/api/v1/sessions", headers=H)
    sess = r.json()["data"][0]
    assert sess["active"]["total_seconds"] == 3600 and sess["integration"] == "plugin"
    r = client.get("/api/v1/sessions/opencode:a", headers=H)
    assert r.status_code == 200
    detail = r.json()
    assert detail["files"] == [{"file": "/opt/A/x.rs", "language": "Rust", "touches": 13, "writes": 13}]
    assert sum(b["total_seconds"] for b in detail["timeline"]) == detail["active"]["total_seconds"] == 3600
    st = client.get("/api/v1/status", params={"machine": "makey"}, headers=H).json()
    assert st["agents"][0]["name"] == "opencode" and st["agents"][0]["integrations"] == ["plugin"]
    assert st["clients"][0]["version"] == "0.2.0"
    assert client.post("/api/v1/events", headers=H, content=b"{bad").status_code == 400
    assert client.post("/api/v1/events", headers=H, json={"events": 5}).status_code == 422
    assert client.get("/api/v1/stats", params={"range": "nope"}, headers=H).status_code == 422
    assert client.get("/api/v1/badge.svg", headers=H).headers["content-type"].startswith("image/svg")
    assert "EventsIn" in client.get("/openapi.json").json()["components"]["schemas"]


def test_gzip_event_batches(env, monkeypatch):
    client = TestClient(create_app(env[0]))
    assert client.get("/api/v1/ping", headers=H).json()["event_gzip"] is True
    batch = {"events": [ev(at(10), "prompt"), ev(at(10, 5), "turn_end")]}
    compressed = gzip.compress(json.dumps(batch).encode())
    r = client.post("/api/v1/events", content=compressed, headers={**H, "Content-Encoding": "gzip"})
    assert r.json()["accepted"] == 2
    assert client.post("/api/v1/events", json=batch, headers=H).json()["duplicates"] == 2
    monkeypatch.setattr("vibetime.api.app.MAX_BODY", 1024)
    for size, status in ((1024, 200), (1025, 413)):
        raw = b"[]".ljust(size)
        for encoding, body in (("identity", raw), ("gzip", gzip.compress(raw))):
            r = client.post("/api/v1/events", content=body, headers={**H, "Content-Encoding": encoding})
            assert r.status_code == status
    r = client.post("/api/v1/events", content=compressed[:-1], headers={**H, "Content-Encoding": "gzip"})
    assert r.status_code == 400


def test_lightweight_routes_skip_unneeded_queries(env, monkeypatch):
    cfg, _, ing, _ = env
    ing.ingest([ev(at(10), "prompt"), ev(at(10, 5), "turn_end", tokens={"input": 17})])
    app = create_app(cfg)
    engine = app.state.engine
    client = TestClient(app)
    span = {"start": DAY.isoformat(), "end": DAY.isoformat()}

    def unexpected(*args):
        pytest.fail("unnecessary lookup for this endpoint")

    with monkeypatch.context() as m:
        m.setattr(engine, "first_activity", unexpected)
        m.setattr(engine, "session_totals", unexpected)
        for path in ("languages", "projects", "models", "machines"):
            r = client.get("/api/v1/" + path, params=span, headers=H)
            assert r.json()["total_seconds"] == 300
        assert client.get("/api/v1/status_bar/today", headers=H).status_code == 200
        assert "5 mins" in client.get("/api/v1/badge.svg", params=span, headers=H).text
    for params in ({"range": "all-time"}, {"end": DAY.isoformat()}):
        stats = client.get("/api/v1/stats", params=params, headers=H).json()
        assert stats["start"] == DAY.isoformat() and stats["totals"]["tokens"]["input"] == 17


def test_session_pages_match_filters_and_sort(env):
    cfg, _, ing, _ = env
    for session, hour, minutes, tokens, project in (
        ("a", 9, 3, 2, "A"), ("b", 10, 7, 1, "B"), ("c", 11, 5, 3, "A"),
    ):
        ing.ingest([ev(at(hour), "prompt", session=session, files=[f"/opt/{project}/x.py"], project=f"/opt/{project}",
                       parent_session="a" if session == "c" else None, title=f"work {session}"),
                    ev(at(hour, minutes), "turn_end", session=session, tokens={"input": tokens})],
                   {"machine": "pc" if project == "A" else "box"})
    client = TestClient(create_app(cfg))

    def page(**params):
        response = client.get("/api/v1/sessions", params={"range": "all_time", **params}, headers=H).json()
        return response["total"], [r["id"] for r in response["data"]]

    for sort, order in (("recent", "cba"), ("oldest", "abc"), ("tokens", "cab"), ("active", "bca")):
        assert page(sort=sort, limit=1, offset=1) == (3, ["opencode:" + order[1]])
        assert page(sort=sort, limit=1, offset=3) == (3, [])
    assert page(project="a", language="python", offset=1) == (2, ["opencode:a"])
    assert page(project="/opt/A", sort="active", limit=1) == (2, ["opencode:c"])
    assert page(agent="codex,opencode", machine="pc,box", q="work", include_subagents=False) == (
        2, ["opencode:b", "opencode:a"])
    assert page(q="no such session") == (0, [])


def test_website(env):
    cfg, *_ = env
    client = TestClient(create_app(cfg))
    for path in ("/", "/dashboard"):
        r = client.get(path)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        assert "__V__" not in r.text and "googleapis" not in r.text
    assert client.get("/assets/site.css").status_code == 200
    assert client.get("/assets/icons.js").status_code == 200
    assert client.get("/assets/fonts/RobotoFlex-latin.woff2").status_code == 200
    assert client.get("/assets/tokens.css").status_code == 200
    ico = client.get("/favicon.ico", follow_redirects=False)
    assert ico.status_code == 200 and ico.headers["content-type"] == "image/x-icon"
    assert client.get("/assets/apple-touch-icon.png").status_code == 200


def test_install_and_download(env):
    cfg, db, ing, eng = env
    client = TestClient(create_app(cfg))
    sh = client.get("/install.sh", params={"key": "vt_abcdefgh"}).text
    assert 'SERVER="http://testserver"' in sh and 'KEY="vt_abcdefgh"' in sh
    assert 'KEY=""' in client.get("/install.sh", params={"key": "$(rm -rf /)"}).text
    assert "$Server = 'http://testserver'" in client.get("/install.ps1").text
    assert client.get("/download/linux/amd64").status_code == 404
    cfg.dist_dir.mkdir()
    (cfg.dist_dir / "vibetime-linux-amd64").write_bytes(b"\x7fELF")
    (cfg.dist_dir / "version.txt").write_text("0.2.0\n")
    r = client.get("/download/linux/x86_64")
    assert r.status_code == 200 and r.content == b"\x7fELF"
    assert client.get("/download/plan9/amd64").status_code == 404
    assert client.get("/api/v1/ping", headers=H).json()["client_version"] == "0.2.0"
    info = client.get("/api/v1/client").json()
    assert info["downloads"] == {"linux-amd64": "http://testserver/download/linux/amd64"}
    cfg.public_url = "https://example.test"
    install = client.get("/api/v1/client").json()["install"]
    assert install["unix"] == "curl -fsSL https://example.test/install.sh | sh"
    assert install["windows_code"] == "$env:VIBETIME_KEY='<INSTALL_CODE>'; irm https://example.test/install.ps1 | iex"
    assert 'SERVER="https://example.test"' in client.get("/install.sh").text


def test_remote_mcp(tmp_path):
    app = create_app(Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist"))
    c = TestClient(app)
    rpc = lambda m, p=None, q="": c.post("/mcp" + q, json={"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}})
    assert rpc("tools/list").status_code == 401
    assert rpc("tools/list", q="?key=bad").status_code == 401
    init = rpc("initialize", {"protocolVersion": "2025-06-18"}, "?key=k").json()
    assert init["result"]["serverInfo"]["name"] == "vibetime"
    names = [t["name"] for t in rpc("tools/list", q="?key=k").json()["result"]["tools"]]
    assert "vibetime_stats" in names
    r = c.post("/mcp", headers={"Authorization": "Bearer k"}, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
               "params": {"name": "vibetime_stats", "arguments": {"range": "last_7_days"}}}).json()
    assert not r["result"].get("isError") and "total_seconds" in r["result"]["content"][0]["text"]

    # tracking: initialize opens a session for the client, requests are activity
    h = {"X-API-Key": "k"}
    r = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 3, "method": "initialize",
               "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-ai", "version": "1"}}})
    sid = r.headers["mcp-session-id"]
    assert sid.startswith("claude-chat.")
    c.post("/mcp", headers={**h, "Mcp-Session-Id": sid}, json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    c.post("/mcp?agent=android-studio", headers=h, json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    sess = c.get("/api/v1/sessions", headers=h, params={"range": "today"}).json()
    rows = sess.get("sessions", sess.get("data", sess)) if isinstance(sess, dict) else sess
    agents = {x.get("agent") for x in rows}
    assert {"claude-chat", "android-studio"} <= agents, rows


def test_custom_agents(tmp_path):
    from vibetime.agents import AGENT_LABELS, CUSTOM_AGENTS, load_custom_agents
    from vibetime.api.mcp import agent_for_client
    d = tmp_path / "agents"; d.mkdir()
    (d / "secret.toml").write_text('name = "Secret Agent"\nmcp_client = "secret ?chat"\n')
    (d / "badrx.toml").write_text('mcp_client = "("\n')
    (d / "secret.svg").write_text('<svg viewBox="0 0 10 10" onload="x()"><script>bad()</script><path d="M0 0h10" onclick="y()"/></svg>')
    (d / "broken.toml").write_text("name = ")
    try:
        load_custom_agents(d)
        assert list(CUSTOM_AGENTS) == ["badrx", "secret"] and AGENT_LABELS["secret"] == "Secret Agent"
        assert agent_for_client("Secret Chat 2") == "secret" and agent_for_client("ChatGPT") == "chatgpt"
        ic = CUSTOM_AGENTS["secret"]["icon"]
        assert ic["viewBox"] == "0 0 10 10" and ic["body"] == '<path d="M0 0h10"/>'
        c = TestClient(create_app(Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist")))
        assert c.get("/api/v1/agents").status_code == 401
        assert c.get("/api/v1/agents", headers={"X-API-Key": "k"}).json()["custom"][1]["name"] == "Secret Agent"
    finally:
        load_custom_agents(None); AGENT_LABELS.pop("secret", None); AGENT_LABELS.pop("badrx", None)
    assert agent_for_client("Secret Chat 2") == "secret-chat-2"


def test_tokens_of_a_continued_session_stay_on_their_day(env):
    cfg, db, ing, eng = env
    nxt = int(datetime(2026, 10, 2, 12, 0, tzinfo=TZ).timestamp() * 1000)
    ing.ingest([ev(at(10), "prompt", session="long"),
                ev(at(10, 5), "turn_end", session="long", duration_ms=5 * MIN,
                   tokens={"input": 1000, "output": 100, "cache_read": 40_000_000}),
                ev(nxt, "prompt", session="long"),
                ev(nxt + 4 * MIN, "turn_end", session="long", duration_ms=4 * MIN,
                   tokens={"input": 10, "output": 5, "cache_read": 300})])
    today = eng.summary(TimeRange("day", date(2026, 10, 2), date(2026, 10, 2), TZ))
    assert today["totals"]["tokens"] == {"input": 10, "output": 5, "reasoning": 0, "cache_read": 300, "cache_write": 0}
    assert today["totals"]["prompts"] == 1
    assert day(eng)["totals"]["tokens"]["cache_read"] == 40_000_000
    both = eng.summary(TimeRange("r", DAY, date(2026, 10, 2), TZ))
    assert both["totals"]["tokens"]["cache_read"] == 40_000_300


def test_old_session_totals_are_spread_over_activity(tmp_path):
    from vibetime.db import backfill_usage
    cfg = Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path / "dist")
    db = Database(cfg.database)
    conn = db.connect()
    conn.execute("INSERT INTO sessions(id, source, native_id, started_at, ended_at, tokens_input, n_prompts) "
                 "VALUES ('s', 'opencode', 's', ?, ?, 1001, 3)", (at(10), at(13)))
    for ts in (at(10), at(10, 1), at(13)):
        conn.execute("INSERT INTO heartbeats(session_id, source, ts, kind) VALUES ('s', 'opencode', ?, 'tool')", (ts,))
    backfill_usage(conn)
    rows = conn.execute("SELECT bucket, tokens_input, n_prompts FROM session_usage ORDER BY bucket").fetchall()
    assert [tuple(r) for r in rows] == [(at(10), 667, 2), (at(13), 334, 1)]


def test_default_models_are_per_account(env):
    cfg, db, ing, eng = env
    db.set_meta("default_models", json.dumps({"secret": "claude-opus-5.5", "bad": 3}))
    # events without a model count under this account's model for the agent, an explicit one wins
    ing.ingest([ev(at(10), "prompt", agent="secret"), ev(at(10, 20), "turn_end", agent="secret", duration_ms=20 * MIN),
                ev(at(12), "prompt", agent="secret", session="b", model="gpt-5"),
                ev(at(12, 10), "turn_end", agent="secret", session="b", duration_ms=10 * MIN),
                ev(at(14), "prompt", agent="other", session="c"),
                ev(at(14, 5), "turn_end", agent="other", session="c", duration_ms=5 * MIN)])
    models = {m["name"]: m["total_seconds"] for m in day(eng)["models"]}
    assert models == {"claude-opus-5.5": 20 * 60, "gpt-5": 10 * 60, "Unknown": 5 * 60}, models


def test_public_view_folds_private_agents():
    from vibetime.agents import CUSTOM_AGENTS
    from vibetime.api.security import scrub
    CUSTOM_AGENTS["secret"] = CUSTOM_AGENTS["secret2"] = {"id": "secret", "name": "Secret", "icon": None}
    try:
        s = scrub({"agents": [{"name": "secret", "label": "Secret", "total_seconds": 3000, "percent": 50.0},
                              {"name": "opencode", "total_seconds": 2400, "percent": 40.0},
                              {"name": "secret2", "total_seconds": 600, "percent": 10.0}], "projects": [{"name": "x"}]})
    finally:
        CUSTOM_AGENTS.pop("secret"); CUSTOM_AGENTS.pop("secret2")
    assert [(a["name"], a["total_seconds"], a["percent"]) for a in s["agents"]] == [("private", 3600, 60.0), ("opencode", 2400, 40.0)]
    assert "Secret" not in str(s) and s["projects"] == [] and s["agents"][0]["text"] == "1 hr"
