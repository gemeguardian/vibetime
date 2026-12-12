"""Remote MCP server (Streamable HTTP, JSON responses): POST /mcp with an OAuth access token (apps sign in
through /oauth/authorize), an MCP key from the account page or the legacy server key (Bearer, X-API-Key
or ?key=). Clients that can only reach an HTTP MCP (chat apps like Claude or ChatGPT; Android Studio)
are tracked like any agent: initialize starts a session, every request is activity. The agent id comes
from ?agent=... or the client's name. Stats tools are thin wrappers over the REST API, called in-process."""
from __future__ import annotations

import json
import re
import time
import uuid
from collections import OrderedDict
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import __version__
from ..agents import CUSTOM_CLIENTS

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

RANGE = {"type": "string", "description": "today, yesterday, this_week, last_week, last_7_days, last_30_days, "
         "last_N_days, this_month, last_month, this_year, last_year, all_time"}
DAY = {"type": "string", "description": "YYYY-MM-DD"}
FILTERS = {
    "agent": {"type": "string", "description": "filter by agent id, e.g. claude-code, codex, opencode"},
    "project": {"type": "string", "description": "filter by project name"},
    "language": {"type": "string", "description": "filter by language"},
    "model": {"type": "string", "description": "filter by model"},
}

TOOLS = [
    {
        "name": "vibetime_stats",
        "title": "Vibe coding stats",
        "description": "Time spent vibe coding with AI agents for a period: total, daily average, best day, "
                       "breakdown by agents, models, projects, languages, activity and tokens. "
                       "Default period: today. Use start/end for custom dates.",
        "inputSchema": {"type": "object", "properties": {
            "range": RANGE, "start": DAY, "end": DAY, **FILTERS,
            "limit": {"type": "integer", "description": "max items per breakdown (default 10)"}}},
        "path": "/api/v1/stats", "defaults": {"range": "today", "limit": 10},
    },
    {
        "name": "vibetime_daily",
        "title": "Time per day",
        "description": "Vibe coding time per day for a period (default last 7 days).",
        "inputSchema": {"type": "object", "properties": {"range": RANGE, "start": DAY, "end": DAY, **FILTERS}},
        "path": "/api/v1/summaries", "defaults": {"range": "last_7_days", "limit": 3},
    },
    {
        "name": "vibetime_sessions",
        "title": "Agent sessions",
        "description": "Recent AI agent sessions: title, agent, project, model, active time, tokens.",
        "inputSchema": {"type": "object", "properties": {
            "range": RANGE, "start": DAY, "end": DAY, **FILTERS,
            "q": {"type": "string", "description": "search in session titles"},
            "sort": {"type": "string", "enum": ["recent", "active", "tokens", "oldest"]},
            "limit": {"type": "integer", "description": "default 10"}}},
        "path": "/api/v1/sessions", "defaults": {"limit": 10, "sort": "recent"},
    },
    {
        "name": "vibetime_streaks",
        "title": "Streaks",
        "description": "Current and longest streak of days with vibe coding.",
        "inputSchema": {"type": "object", "properties": {}},
        "path": "/api/v1/streaks", "defaults": {},
    },
    {
        "name": "vibetime_hours",
        "title": "Time by hour of day",
        "description": "Distribution of vibe coding time by hour of day (0-23) for a period.",
        "inputSchema": {"type": "object", "properties": {"range": RANGE, "start": DAY, "end": DAY, **FILTERS}},
        "path": "/api/v1/insights/hours", "defaults": {"range": "last_30_days"},
    },
    {
        "name": "vibetime_status",
        "title": "Tracked agents and machines",
        "description": "Which agents and machines report to vibetime and when they were last active.",
        "inputSchema": {"type": "object", "properties": {}},
        "path": "/api/v1/status", "defaults": {},
    },
]
BY_NAME = {t["name"]: t for t in TOOLS}

# clientInfo.name -> agent id
CLIENTS = [(re.compile(p, re.I), a) for p, a in [
    (r"claude", "claude-chat"), (r"openai|chatgpt", "chatgpt"),
    (r"android|studio-bot", "android-studio"), (r"perplexity", "perplexity"), (r"le ?chat|mistral", "le-chat"),
]]


def agent_for_client(name: str | None) -> str:
    name = (name or "").strip()
    for rx, agent in (*CUSTOM_CLIENTS, *CLIENTS):   # private agents first
        if rx.search(name):
            return agent
    slug = re.sub(r"[^a-z0-9.-]+", "-", name.lower()).strip("-")[:40]
    return slug or "remote-mcp"


DROP = {"hours", "minutes", "digital", "start_ms", "end_ms", "project_root", "cwd"}


def _compact(v):
    """Shrinks API payloads for LLMs: drops redundant duration fields and empty values."""
    if isinstance(v, dict):
        return {k: _compact(x) for k, x in v.items() if k not in DROP and x not in (None, [], {}, "")}
    if isinstance(v, list):
        return [_compact(x) for x in v]
    if isinstance(v, float):
        return round(v, 1)
    return v


async def _call(app, principal, path: str, query: dict, body: bytes | None = None) -> tuple[int, bytes]:
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST" if body else "GET",
        "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": urlencode(query).encode(), "server": ("internal", 80), "client": ("127.0.0.1", 0),
        "headers": [(b"host", b"internal")] + ([(b"content-type", b"application/json")] if body else []),
        "vt_principal": principal,   # the caller, already authenticated by /mcp
    }
    out = {"status": 500, "body": b""}

    async def receive():
        return {"type": "http.request", "body": body or b"", "more_body": False}

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"] = m["status"]
        elif m["type"] == "http.response.body":
            out["body"] += m.get("body", b"")

    await app(scope, receive, send)
    return out["status"], out["body"]


def mount_mcp(app, cfg, gate) -> None:
    """gate: security.Gate (resolves tokens to accounts)."""

    def ok(id_, result):
        return {"jsonrpc": "2.0", "id": id_, "result": result}

    def err(id_, code, msg):
        return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": msg}}

    base = (cfg.public_url or "").rstrip("/")
    brand = {"websiteUrl": base, "icons": [   # server logo for MCP clients
        {"src": f"{base}/assets/favicon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
        {"src": f"{base}/assets/icon-512.png", "mimeType": "image/png", "sizes": ["512x512"]},
    ]} if base else {}

    sessions: OrderedDict[str, dict] = OrderedDict()   # Mcp-Session-Id -> {agent, version}

    async def track(ctx: dict, etype: str, **extra):
        ev = {"id": uuid.uuid4().hex, "ts": int(time.time() * 1000), "agent": ctx["agent"],
              "session": ctx["session"], "type": etype, "integration": "mcp-remote",
              "agent_version": ctx.get("version"), "machine": ctx.get("machine") or "cloud",
              **{k: v for k, v in extra.items() if v}}
        body = json.dumps({"client": {"machine": ev["machine"]}, "events": [ev]}).encode()
        try:
            await _call(app, ctx["principal"], "/api/v1/events", {}, body)
        except Exception:
            pass

    async def handle(msg: dict, ctx: dict):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return err(None, -32600, "invalid request")
        method, id_, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if id_ is None:  # notification (initialized, cancelled, ...)
            return None
        if method == "initialize":
            info = params.get("clientInfo") or {}
            if not ctx["agent_forced"]:
                ctx["agent"] = agent_for_client(info.get("name"))
            ctx["version"] = str(info.get("version") or "")[:40] or None
            ctx["session"] = ctx["new_session"] = f"{ctx['agent']}.{uuid.uuid4().hex}"   # agent survives restarts
            sessions[ctx["session"]] = {"agent": ctx["agent"], "version": ctx["version"]}
            while len(sessions) > 2000:
                sessions.popitem(last=False)
            await track(ctx, "session_start")
            want = params.get("protocolVersion")
            return ok(id_, {
                "protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "vibetime", "title": "vibetime", "version": __version__, **brand},
                "instructions": "Use the tools to answer questions about coding time, agents, models, projects, "
                                "tokens, sessions and streaks. Durations are in seconds with a human 'text' field.",
            })
        if method == "ping":
            return ok(id_, {})
        if method == "tools/list":
            await track(ctx, "activity")
            return ok(id_, {"tools": [{k: v for k, v in t.items() if k not in ("path", "defaults")}
                                      for t in TOOLS]})
        if method == "tools/call":
            await track(ctx, "tool", tool=str(params.get("name"))[:80])
            tool = BY_NAME.get(params.get("name"))
            if not tool:
                return err(id_, -32602, f"unknown tool {params.get('name')!r}")
            args = {k: v for k, v in (params.get("arguments") or {}).items()
                    if v not in (None, "") and k in tool["inputSchema"]["properties"]}
            query = {**tool["defaults"], **args}
            if ("start" in args or "end" in args) and "range" not in args:
                query.pop("range", None)
            if tool["name"] == "vibetime_stats":
                query.setdefault("lang", "en")
            status, body = await _call(app, ctx["principal"], tool["path"], query)
            try:
                data = json.loads(body)
            except ValueError:
                data = {"detail": body.decode(errors="replace")}
            if status >= 400:
                return ok(id_, {"isError": True, "content": [
                    {"type": "text", "text": f"error {status}: {data.get('detail', data)}"}]})
            data = _compact(data)
            return ok(id_, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                            "structuredContent": data if isinstance(data, dict) else {"data": data}})
        if method in ("resources/list", "prompts/list"):
            return ok(id_, {method.split("/")[0]: []})
        return err(id_, -32601, f"method not found: {method}")

    @app.post("/mcp", include_in_schema=False)
    async def mcp_post(request: Request):
        # https://host/mcp?key=... for clients without headers
        try:
            principal = gate.resolve(request, query_keys=("key", "api_key"), allow_public=False)
        except HTTPException as e:
            if e.status_code != 401:
                return JSONResponse({"error": e.detail}, status_code=e.status_code)
            principal = None
        if not principal or not principal.can("mcp"):
            meta = gate.base_url(request) + "/.well-known/oauth-protected-resource"
            return JSONResponse({"error": "invalid_token", "error_description": "sign in or use an MCP key"},
                                status_code=401, headers={
                                    "WWW-Authenticate": f'Bearer resource_metadata="{meta}", scope="mcp"'})
        try:
            payload = await request.json()
        except ValueError:
            return JSONResponse(err(None, -32700, "parse error"), status_code=400)
        forced = re.sub(r"[^a-z0-9.-]+", "-", (request.query_params.get("agent") or "").lower()).strip("-")[:40]
        sid = (request.headers.get("mcp-session-id") or "")[:100]
        known = sessions.get(sid) or {}
        agent = forced or known.get("agent") or (sid.split(".", 1)[0] if "." in sid else "") or "remote-mcp"
        # clients without session ids (stateless): one session per agent per day
        ctx = {"principal": principal, "agent": agent, "agent_forced": bool(forced), "version": known.get("version"),
               "session": sid or f"{agent}-{time.strftime('%Y%m%d')}", "new_session": None}
        if isinstance(payload, list):
            replies = [r for r in [await handle(m, ctx) for m in payload] if r is not None]
            body = JSONResponse(replies) if replies else Response(status_code=202)
        else:
            reply = await handle(payload, ctx)
            body = JSONResponse(reply) if reply is not None else Response(status_code=202)
        if ctx["new_session"]:
            body.headers["Mcp-Session-Id"] = ctx["new_session"]
        return body

    @app.get("/mcp", include_in_schema=False)
    async def mcp_get():
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.delete("/mcp", include_in_schema=False)
    async def mcp_delete():
        return Response(status_code=204)
