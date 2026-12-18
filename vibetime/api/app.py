"""HTTP API (FastAPI). Interactive docs: /docs, schema: /openapi.json."""

import gzip
import json
import logging
import time
import zlib
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from .. import __version__
from ..abuse import FlagCache, IngestLimiter
from ..accounts import Accounts, Principal
from ..agents import AGENT_LABELS, CUSTOM_AGENTS
from ..config import Config, load_config
from ..db import USAGE_COLS, Database
from ..events import EventIngestor
from ..installers import INSTALL_PS1, INSTALL_SH, install_commands, render_installer
from ..languages import language_for_path
from ..stats import StatsEngine, iso
from ..tenants import Tenant, Tenants
from ..timeutil import TimeRange, duration_obj, get_tz, humanize, local_date, resolve_range
from . import schemas as S
from .auth_routes import mount_auth
from .mcp import mount_mcp
from .oauth import mount_oauth
from .security import Gate, scrub

MAX_EVENTS = 10_000
MAX_BODY = 32 * 1024 * 1024
OSES = {"linux", "darwin", "windows"}
ARCHES = {"amd64", "arm64"}


class State:
    cfg: Config
    db: Database
    engine: StatsEngine
    ingestor: EventIngestor
    accounts: Accounts
    tenants: Tenants
    gate: Gate
    limiter: IngestLimiter
    flags: FlagCache


def client_version(cfg: Config) -> str | None:
    try:
        return (cfg.dist_dir / "version.txt").read_text().strip() or None
    except OSError:
        return None


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    st = State()
    st.cfg = cfg
    st.accounts = Accounts(cfg.auth_db_path, cfg.auth.owner or "owner")
    st.tenants = Tenants(cfg)
    owner = st.tenants.get(st.accounts.owner())   # the owner keeps the original database
    st.db, st.engine, st.ingestor = owner.db, owner.engine, owner.ingestor
    st.gate = gate = Gate(cfg, st.accounts, st.tenants)
    st.limiter, st.flags = IngestLimiter(cfg), FlagCache()

    app = FastAPI(
        title="vibetime", docs_url=None,
        version=__version__,
        description=(
            "WakaTime for vibecoders: how much time you spend coding *with AI agents*.\n\n"
            "Every AI coding tool reports through the `vibetime` client (hooks, plugins, MCP): "
            "install it with `curl -fsSL <server>/install.sh | sh` and confirm the sign-in code in the browser. "
            "Only the time the AI works counts. Events become heartbeats; a pause between two heartbeats "
            "of a session counts fully when the AI was busy during it (it opens with a prompt or work and "
            "closes with work or the turn end) and is not longer than `timeout` minutes inside a turn "
            "(`ai_gap_minutes` between tool calls without turns); an open agent, reading the answer and "
            "typing the next prompt count nothing. The pause after the latest event of a busy session "
            "counts up to now while it is within its limit (dropped if nothing comes in time or the next "
            "event is a prompt), and parallel sessions are never double counted.\n\n"
            "Auth: `Authorization: Bearer <token>`, `X-API-Key: <token>` or `?api_key=<token>` (device tokens "
            "from `vibetime login`, API keys from the account page, the legacy server key) or the browser "
            "session cookie. Public profiles: `?user=<login>` on stats endpoints (no projects or machines)."
        ),
    )
    app.state.vt = st

    def openapi():
        if app.openapi_schema:
            return app.openapi_schema
        from fastapi.openapi.utils import get_openapi
        schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
        comps = schema.setdefault("components", {}).setdefault("schemas", {})
        extra = S.EventsIn.model_json_schema(ref_template="#/components/schemas/{model}")
        for k, v in extra.pop("$defs", {}).items():
            comps.setdefault(k, v)
        comps["EventsIn"] = extra
        app.openapi_schema = schema
        return schema

    app.openapi = openapi
    from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
    from html import escape

    origin = (cfg.public_url or "").rstrip("/")

    @app.get("/robots.txt", include_in_schema=False)
    def robots():
        sitemap_url = f"Sitemap: {origin}/sitemap.xml\n" if origin else ""
        return PlainTextResponse("User-agent: *\nAllow: /\n" + sitemap_url)

    @app.get("/sitemap.xml", include_in_schema=False)
    def sitemap(request: Request):
        base = escape(origin or gate.base_url(request).rstrip("/"))
        urls = "".join(f"<url><loc>{base}{path}</loc></url>" for path in ("/", "/docs"))
        return Response(f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                        media_type="application/xml")

    @app.get("/docs/oauth2-redirect", include_in_schema=False)
    def oauth_redirect():
        return get_swagger_ui_oauth2_redirect_html()

    @app.get("/docs", include_in_schema=False)
    def docs(request: Request):
        root = request.scope.get("root_path", "").rstrip("/")
        ui = get_swagger_ui_html(openapi_url=root + app.openapi_url, title="vibetime API · AI coding time and tokens",
                                 oauth2_redirect_url=root + app.swagger_ui_oauth2_redirect_url,
                                 swagger_favicon_url="/assets/favicon.ico")
        head = '<meta name="description" content="Use the vibetime API to track AI coding time, token usage and sessions by project. Explore examples and test requests in Swagger UI.">'
        if origin:
            head += f'<link rel="canonical" href="{escape(origin)}/docs">'
        head += '<script type="application/ld+json">{"@context":"https://schema.org","@type":"TechArticle","headline":"vibetime API guide","inLanguage":"en"}</script>'
        guide = """<header style="max-width:920px;margin:2rem auto;padding:0 20px;font:16px/1.55 system-ui">
        <a href="/">vibetime</a> · <a href="/openapi.json">OpenAPI JSON</a> · <a href="#swagger-ui">Swagger UI</a>
        <h1>vibetime API guide</h1>
        <p>Track active time and token usage across AI coding agents and projects.
        To check the server without an account, open <a href="/api/v1/health">GET /api/v1/health</a>.</p>
        <p>For personal reports, send your API key in the <code>X-API-Key</code> header.
        Start with <code>GET /api/v1/stats/today</code> for a daily summary.
        Use <code>GET /api/v1/sessions</code> to inspect individual sessions.</p>
        <p>Two agents working from 10:00 to 10:20 and 10:10 to 10:30 contribute 30 minutes
        of active time. The ten overlapping minutes count once. Token usage depends on what each agent reports.</p>
        </header>"""
        html = ui.body.decode().replace("</head>", head + "</head>").replace("<body>", "<body>" + guide)
        return Response(html, media_type="text/html")

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(AssetCache)

    if cfg.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=cfg.cors_origins, allow_methods=["*"],
                           allow_headers=["*"])

    # ------------------------------------------------------------------ auth
    def read_principal(request: Request) -> Principal:
        return gate.require(request, "read")

    def ingest_principal(request: Request) -> Principal:
        return gate.require(request, "ingest", allow_public=False)

    Reader = Annotated[Principal, Depends(read_principal)]

    def read_tenant(p: Reader) -> Tenant:
        return st.tenants.get(p.user)

    def private_tenant(p: Reader) -> Tenant:
        if p.public:
            raise HTTPException(404, "not available on public profiles")
        return st.tenants.get(p.user)

    T = Annotated[Tenant, Depends(read_tenant)]
    PT = Annotated[Tenant, Depends(private_tenant)]
    Auth = Depends(read_principal)
    mount_mcp(app, cfg, gate)
    mount_auth(app, st)
    mount_oauth(app, st)

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    # ------------------------------------------------------------- params
    class Common:
        def __init__(
            self,
            p: Reader,
            range: Annotated[str | None, Query(description="today, yesterday, this_week, last_week, "
                                               "last_7_days, last_N_days, this_month, last_month, "
                                               "last_6_months, this_year, last_year, all_time")] = None,
            start: Annotated[str | None, Query(description="YYYY-MM-DD (inclusive)")] = None,
            end: Annotated[str | None, Query(description="YYYY-MM-DD (inclusive)")] = None,
            tz: Annotated[str | None, Query(description="IANA timezone, default from config")] = None,
            lang: Annotated[str, Query(pattern="^(en|ru)$", description="text language")] = "en",
            timeout: Annotated[float | None, Query(
                ge=1, le=240, description="the longest pause inside an AI turn that still counts, minutes")] = None,
            agent: Annotated[str | None, Query(description="filter: agent id(s), comma separated")] = None,
            project: Annotated[str | None, Query(description="filter: project name(s) or root path")] = None,
            language: Annotated[str | None, Query(description="filter: language(s)")] = None,
            model: Annotated[str | None, Query(description="filter: model(s)")] = None,
            machine: Annotated[str | None, Query(description="filter: machine(s)")] = None,
        ):
            self.p, self.t = p, st.tenants.get(p.user)
            self.engine = self.t.engine
            self.range, self.start, self.end, self.lang = range, start, end, lang
            self.tz = get_tz(tz or self.t.cfg.timezone)
            self.timeout_ms = int(timeout * 60_000) if timeout else None
            if p.public:
                project = machine = None
            self.filters = dict(agent=agent, project=project, language=language, model=model, machine=machine)

        def time_range(self, default: str = "today") -> TimeRange:
            return resolve_range(self.range or default, self.tz, self.start, self.end,
                                 first_activity=lambda: self.engine.first_activity(self.tz))

        def out(self, data):
            return scrub(data) if self.p.public else data

        def summary(self, tr: TimeRange, limit=None, *, include_totals: bool = True):
            return self.out(self.engine.summary(tr, lang=self.lang, timeout_ms=self.timeout_ms, limit=limit,
                                                include_totals=include_totals, **self.filters))

    C = Annotated[Common, Depends()]

    # ------------------------------------------------------------- meta
    @app.get("/api/v1/health", tags=["meta"])
    def health():
        return {"status": "ok", "version": __version__, "time": int(time.time() * 1000)}

    @app.get("/api/v1/ping", response_model=S.Ping, tags=["meta"])
    def ping(p: Reader):
        """Checks the token (used by `vibetime setup` / `vibetime status`)."""
        if p.public:
            raise HTTPException(401, "invalid or missing API key")
        return {"ok": True, "version": __version__, "client_version": client_version(cfg), "event_gzip": True,
                "time": int(time.time() * 1000), "user": p.user["login"], "auth": p.kind}

    @app.get("/api/v1/agents", tags=["meta"])
    def agents(p: Reader):
        """Display names of all agents plus private ones (with SVG icons) from the agents folder."""
        if p.public:
            return {"labels": {k: v for k, v in AGENT_LABELS.items() if k not in CUSTOM_AGENTS}, "custom": []}
        return {"labels": AGENT_LABELS, "custom": list(CUSTOM_AGENTS.values())}

    @app.get("/api/v1/status", response_model=S.Status, tags=["meta"], dependencies=[Auth])
    def status(t: PT, machine: Annotated[str | None, Query(description="only this machine")] = None):
        """What reports here: agents (with integration type and last activity) and client machines."""
        with t.db.use() as conn:
            tz = get_tz(t.cfg.timezone)
            where, args = ("WHERE machine = ?", (machine,)) if machine else ("", ())
            agents = []
            last = 0
            for r in conn.execute(
                    "SELECT source, COUNT(*) AS sessions, SUM(n_heartbeats) AS heartbeats, MIN(started_at) AS first, "
                    "MAX(ended_at) AS last, MAX(last_event_at) AS latest_event, "
                    "GROUP_CONCAT(DISTINCT integration) AS integrations, "
                    f"GROUP_CONCAT(DISTINCT machine) AS machines FROM sessions {where} GROUP BY source "
                    "ORDER BY last DESC", args):
                last = max(last, r["latest_event"] or 0)
                agents.append(S.AgentStatus(
                    name=r["source"], label=AGENT_LABELS.get(r["source"], r["source"]), sessions=r["sessions"] or 0,
                    heartbeats=r["heartbeats"] or 0,
                    first_activity=iso(r["first"], tz) if r["first"] else None,
                    last_activity=iso(r["last"], tz) if r["last"] else None,
                    integrations=sorted(filter(None, (r["integrations"] or "").split(","))),
                    machines=sorted(filter(None, (r["machines"] or "").split(",")))))
            clients = [S.ClientStatus(
                machine=r["machine"], version=r["version"], os=r["os"], arch=r["arch"],
                first_seen=iso(r["first_seen"], tz) if r["first_seen"] else None,
                last_seen=iso(r["last_seen"], tz) if r["last_seen"] else None, events=r["events"] or 0)
                for r in conn.execute(f"SELECT * FROM clients {where} ORDER BY last_seen DESC", args)]
            return S.Status(
                version=__version__, client_version=client_version(cfg), timezone=t.cfg.timezone,
                timeout_minutes=cfg.timeout_minutes, sessions=sum(a.sessions for a in agents),
                heartbeats=sum(a.heartbeats for a in agents), last_event=iso(last, tz) if last else None,
                agents=agents, clients=clients)

    # ------------------------------------------------------------- stats
    @app.get("/api/v1/stats", response_model=S.Summary, tags=["stats"], dependencies=[Auth])
    def stats(c: C, limit: Annotated[int | None, Query(ge=1, le=500)] = None):
        """Totals + breakdown by language, project, agent and model for a range (default today)."""
        return c.summary(c.time_range(), limit)

    @app.get("/api/v1/stats/today", response_model=S.Summary, tags=["stats"], dependencies=[Auth])
    def stats_today(c: C, limit: Annotated[int | None, Query(ge=1, le=500)] = None):
        c.range, c.start, c.end = "today", None, None
        return c.summary(c.time_range(), limit)

    @app.get("/api/v1/stats/{range_name}", response_model=S.Summary, tags=["stats"], dependencies=[Auth])
    def stats_range(range_name: str, c: C, limit: Annotated[int | None, Query(ge=1, le=500)] = None):
        c.range, c.start, c.end = range_name, None, None
        return c.summary(c.time_range(), limit)

    @app.get("/api/v1/status_bar/today", response_model=S.StatusBar, tags=["stats"], dependencies=[Auth])
    def status_bar(c: C):
        """Tiny payload for status bars / widgets / bots."""
        c.range, c.start, c.end = "today", None, None
        tr = c.time_range()
        s = c.summary(tr, 3, include_totals=False)
        return S.StatusBar(text=s["text"], digital=s["digital"], total_seconds=s["total_seconds"],
                           human_readable=s["human_readable"],
                           languages=[x["name"] for x in s["languages"]],
                           agents=[x["label"] for x in s["agents"]],
                           projects=[x["name"] for x in s["projects"]], date=tr.start.isoformat())

    def _dimension(dim: str):
        def handler(c: C, limit: Annotated[int | None, Query(ge=1, le=500)] = None):
            s = c.summary(c.time_range(), limit, include_totals=False)
            keys = ("range", "start", "end", "timezone", "days", "total_seconds", "text", "digital")
            return {**{k: s[k] for k in keys}, "data": s[dim]}
        handler.__name__ = f"list_{dim}"
        handler.__doc__ = f"Time per {dim[:-1]} for a range (default today)."
        return handler

    # /agents already serves the integration catalogue, not a stats dimension.
    for dim in ("languages", "projects", "models", "machines"):
        app.get(f"/api/v1/{dim}", tags=["stats"], dependencies=[Auth])(_dimension(dim))

    @app.get("/api/v1/summaries", response_model=S.Summaries, tags=["stats"], dependencies=[Auth])
    def summaries(c: C, limit: Annotated[int | None, Query(ge=1, le=100)] = 5):
        """Per-day breakdown (default last 7 days)."""
        tr = c.time_range("last_7_days")
        if tr.days > 1100:
            raise HTTPException(422, "summaries range is limited to ~3 years, use /calendar")
        days = c.out(c.engine.daily(tr, lang=c.lang, timeout_ms=c.timeout_ms, limit=limit, **c.filters))
        total = sum(d["total_seconds"] for d in days)
        return {**tr.as_dict(), "cumulative_total": duration_obj(total, c.lang),
                "daily_average": duration_obj(total / tr.days, c.lang), "data": days}

    @app.get("/api/v1/durations", response_model=S.Durations, tags=["stats"], dependencies=[Auth])
    def durations(
        c: C,
        date_: Annotated[str | None, Query(alias="date", description="YYYY-MM-DD, default today")] = None,
        slice_by: Annotated[str | None, Query(pattern="^(language|project|agent|model|session|machine)$")] = None,
        merge_gap: Annotated[float, Query(ge=0, le=240, description="merge blocks separated by <= N minutes")] = 0,
    ):
        """Continuous activity blocks for a day (timeline)."""
        if c.p.public:
            raise HTTPException(404, "not available on public profiles")
        if date_:
            c.range, c.start, c.end = None, date_, date_
        tr = c.time_range("today")
        if tr.days > 31:
            raise HTTPException(422, "durations range is limited to 31 days")
        data = c.engine.durations(tr, slice_by=slice_by, timeout_ms=c.timeout_ms,
                                   merge_gap_ms=int(merge_gap * 60_000), lang=c.lang, **c.filters)
        total = sum(b["total_seconds"] for b in data)
        return {**tr.as_dict(), "slice_by": slice_by, "total": duration_obj(total, c.lang), "data": data}

    @app.get("/api/v1/insights/hours", response_model=S.Hourly, tags=["insights"], dependencies=[Auth])
    def insights_hours(c: C):
        """When you vibecode: time per hour of day and weekday (default last 30 days)."""
        return c.engine.hourly(c.time_range("last_30_days"), lang=c.lang, timeout_ms=c.timeout_ms, **c.filters)

    @app.get("/api/v1/calendar", response_model=S.Calendar, tags=["insights"], dependencies=[Auth])
    def calendar(c: C):
        """GitHub-style heatmap data (default last year)."""
        tr = c.time_range("last_year")
        return {**tr.as_dict(), "data": c.engine.calendar(tr, timeout_ms=c.timeout_ms, **c.filters)}

    @app.get("/api/v1/streaks", response_model=S.Streaks, tags=["insights"], dependencies=[Auth])
    def streaks(t: T, tz: str | None = None, min_minutes: Annotated[float, Query(ge=0, le=1440)] = 1,
                timeout: Annotated[float | None, Query(ge=1, le=240)] = None):
        """Consecutive days with at least `min_minutes` of vibecoding."""
        return t.engine.streaks(get_tz(tz or t.cfg.timezone), min_seconds=int(min_minutes * 60),
                                 timeout_ms=int(timeout * 60_000) if timeout else None)

    # ------------------------------------------------------------- sessions
    def _session_out(engine: StatsEngine, row, active_ms: int, tz, usage: dict | None = None) -> dict:
        r = dict(row)
        if usage is not None:   # counters inside the requested range instead of the whole session
            r.update({c: 0 for c in USAGE_COLS}, **usage)
        return {
            "id": r["id"], "agent": r["source"], "agent_label": AGENT_LABELS.get(r["source"], r["source"]),
            "title": r["title"], "project": engine.project_display(r["project_root"]),
            "project_root": r["project_root"], "cwd": r["cwd"], "parent_id": r["parent_id"],
            "model": r["model"], "languages": json.loads(r["languages"] or "[]"),
            "started_at": iso(r["started_at"], tz) if r["started_at"] else None,
            "ended_at": iso(r["ended_at"], tz) if r["ended_at"] else None,
            "active": duration_obj(active_ms / 1000),
            "wall_clock": duration_obj(((r["ended_at"] or 0) - (r["started_at"] or 0)) / 1000),
            "prompts": r["n_prompts"], "responses": r["n_responses"], "tool_calls": r["n_tools"],
            "tokens": {"input": r["tokens_input"], "output": r["tokens_output"],
                       "reasoning": r["tokens_reasoning"], "cache_read": r["tokens_cache_read"],
                       "cache_write": r["tokens_cache_write"]},
            "lines_added": r["lines_added"], "lines_removed": r["lines_removed"],
            "machine": r["machine"], "integration": r["integration"], "agent_version": r["agent_version"],
        }

    @app.get("/api/v1/sessions", response_model=S.SessionList, tags=["sessions"], dependencies=[Auth])
    def sessions(
        c: C,
        q: Annotated[str | None, Query(description="search in title / cwd")] = None,
        sort: Annotated[str, Query(pattern="^(recent|active|tokens|oldest)$")] = "recent",
        include_subagents: bool = True,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        """Agent sessions overlapping the range (default all time) with their active time."""
        if c.p.public:
            raise HTTPException(404, "not available on public profiles")
        tr = c.time_range("all_time")
        where, args = ["(ended_at >= ? AND started_at < ?)"], [tr.start_ms, tr.end_ms]
        f = c.filters
        for name, column in (("agent", "source"), ("machine", "machine")):
            if f[name]:
                values = f[name].split(",")
                where.append(f"{column} IN ({','.join('?' * len(values))})")
                args.extend(values)
        if f["model"]:
            where.append("LOWER(model) = LOWER(?)")
            args.append(f["model"])
        if q:
            where.append("(title LIKE ? OR cwd LIKE ? OR project_root LIKE ?)")
            args += [f"%{q}%"] * 3
        if not include_subagents:
            where.append("parent_id IS NULL")
        source = "FROM sessions WHERE " + " AND ".join(where)
        order = {"recent": "ended_at DESC", "oldest": "started_at",
                 "tokens": "(tokens_input + tokens_output) DESC"}.get(sort)
        query = f"SELECT * {source}" + (f" ORDER BY {order}" if order else "")
        # Project aliases, JSON language lists and computed active time require Python.
        # Otherwise read just the requested page, counting in the same SQLite snapshot.
        sql_page = order is not None and not (f["project"] or f["language"])
        if sql_page:
            with c.t.db.use() as conn, conn:
                conn.execute("BEGIN")
                total = conn.execute(f"SELECT COUNT(*) {source}", args).fetchone()[0]
                rows = (conn.execute(query + " LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
                        if offset < total else [])
        else:
            with c.t.db.use() as conn:
                rows = conn.execute(query, args).fetchall()
            if f["project"]:
                roots = set(f["project"].split(","))
                names = {root.lower() for root in roots}
                rows = [r for r in rows if r["project_root"] in roots or
                        (c.engine.project_display(r["project_root"]) or "").lower() in names]
            if f["language"]:
                want = set(f["language"].lower().split(","))
                rows = [r for r in rows if any(x.lower() in want for x in json.loads(r["languages"] or "[]"))]
            total = len(rows)
        result = {"total": total, "limit": limit, "offset": offset}
        if offset >= total:
            return {**result, "data": []}
        active = c.engine.session_active(tr, c.timeout_ms)
        if sort == "active":
            rows.sort(key=lambda r: -active.get(r["id"], 0))
        page = rows if sql_page else rows[offset:offset + limit]
        usage = c.engine.session_usage([r["id"] for r in page], tr.start_ms, tr.end_ms)
        return {**result,
                "data": [_session_out(c.engine, r, active.get(r["id"], 0), c.tz, usage.get(r["id"], {}))
                         for r in page]}

    @app.get("/api/v1/sessions/{session_id:path}", response_model=S.SessionDetail, tags=["sessions"],
             dependencies=[Auth])
    def session_detail(session_id: str, c: C):
        """One session: active time, timeline blocks, touched files, tool usage."""
        if c.p.public:
            raise HTTPException(404, "not available on public profiles")
        with c.t.db.use() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
            if not row:
                raise HTTPException(404, "session not found")
            tz = c.tz
            tr = TimeRange("session", local_date(row["started_at"], tz), local_date(row["ended_at"], tz), tz)
            segs = [s for s in c.engine.segments(tr.start_ms, tr.end_ms, c.timeout_ms) if s.session_id == session_id]
            active = sum(s.ms for s in segs)
            timeline = c.engine.durations_from_segments(segs, tz, slice_by="session", lang=c.lang)
            files: dict[str, dict] = {}
            tools: Counter[str] = Counter()
            for f, tool, w in conn.execute(
                    "SELECT file, tool, is_write FROM heartbeats WHERE session_id=? AND kind='tool'",
                    (session_id,)):
                if tool:
                    tools[tool] += 1
                if f:
                    if f not in files:
                        files[f] = {"file": f, "language": language_for_path(f), "touches": 0, "writes": 0}
                    it = files[f]
                    it["touches"] += 1
                    it["writes"] += int(w)
            out = _session_out(c.engine, row, active, tz)
            out["timeline"] = timeline
            out["files"] = sorted(files.values(), key=lambda x: (-x["writes"], -x["touches"]))[:200]
            out["tools"] = dict(tools.most_common())
            return out

    # ------------------------------------------------------------- ingest API
    @app.post("/api/v1/events", response_model=S.EventsResult, tags=["ingest"],
              openapi_extra={"requestBody": {"required": True, "content": {"application/json": {
                  "schema": {"$ref": "#/components/schemas/EventsIn"}}}}})
    async def push_events(request: Request, p: Annotated[Principal, Depends(ingest_principal)]):
        """Activity events from the `vibetime` client (hooks / plugins / MCP). Up to 10000 per call.

        Body: `{"client": {version, os, arch, machine}, "events": [EventIn, ...]}` (a bare list also works).
        Events are idempotent by `id`, so clients can safely retry. Events older than 30 days are
        skipped (`too_old`). Over the per-account budget the answer is 429 with Retry-After: keep the
        batch and send it again later (the `vibetime` client does).
        """
        uid = p.uid
        if wait := st.limiter.check(uid, 0, dry=True):
            raise _too_many(wait)
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "request body too large")
        if request.headers.get("content-encoding", "").lower() == "gzip":
            try:
                with gzip.GzipFile(fileobj=BytesIO(raw), mode="rb") as body:
                    raw = body.read(MAX_BODY + 1)
            except (OSError, EOFError, zlib.error):
                raise HTTPException(400, "bad gzip body")
            if len(raw) > MAX_BODY:
                raise HTTPException(413, "request body too large")
        try:
            payload = json.loads(raw or b"null")
        except ValueError:
            raise HTTPException(400, "body is not valid JSON")
        client: dict = {}
        if isinstance(payload, dict):
            client = payload.get("client") if isinstance(payload.get("client"), dict) else {}
            events = payload.get("events")
        else:
            events = payload
        if not isinstance(events, list):
            raise HTTPException(422, "expected {\"events\": [...]}")
        if len(events) > MAX_EVENTS:
            raise HTTPException(413, f"too many events in one request (max {MAX_EVENTS})")
        events = [e for e in events if isinstance(e, dict)]
        if wait := st.limiter.check(uid, len(events)):
            raise _too_many(wait)
        ip = gate.ip(request)
        from starlette.concurrency import run_in_threadpool
        def ingest():   # opening a user's database (on a cache miss) is file I/O: not on the event loop
            return st.tenants.get(p.user).ingestor.ingest(events, client, ip)
        return await run_in_threadpool(ingest)

    # ------------------------------------------------------------- client distribution
    @app.get("/install.sh", response_class=PlainTextResponse, tags=["client"])
    def install_sh(request: Request, key: str | None = None):
        """Client installer for Linux/macOS: `curl -fsSL <server>/install.sh | sh` (optionally `-s -- --key vte_...`)."""
        return PlainTextResponse(render_installer(INSTALL_SH, gate.base_url(request), key),
                                 media_type="text/x-shellscript")

    @app.get("/install.ps1", response_class=PlainTextResponse, tags=["client"])
    def install_ps1(request: Request, key: str | None = None):
        """Client installer for Windows: `irm <server>/install.ps1 | iex` (install code via $env:VIBETIME_KEY)."""
        return PlainTextResponse(render_installer(INSTALL_PS1, gate.base_url(request), key))

    @app.get("/download/{os_name}/{arch}", tags=["client"])
    def download(os_name: str, arch: str):
        """Prebuilt `vibetime` client binary (os: linux|darwin|windows, arch: amd64|arm64)."""
        os_name, arch = os_name.lower(), arch.lower().replace("x86_64", "amd64").replace("aarch64", "arm64")
        if os_name not in OSES or arch not in ARCHES:
            raise HTTPException(404, "unknown platform")
        name = f"vibetime-{os_name}-{arch}" + (".exe" if os_name == "windows" else "")
        path = cfg.dist_dir / name
        if not path.is_file():
            raise HTTPException(404, f"no build for {os_name}/{arch} (run client/build.sh)")
        return FileResponse(path, media_type="application/octet-stream", filename=name,
                            headers={"X-Vibetime-Version": client_version(cfg) or ""})

    @app.get("/api/v1/client", tags=["client"])
    def client_info(request: Request):
        """Latest client version, downloads and one-line install commands."""
        base = gate.base_url(request)
        builds = [p.name.removeprefix("vibetime-").removesuffix(".exe")
                  for p in sorted(cfg.dist_dir.glob("vibetime-*"))]
        keyed = install_commands(base, "<INSTALL_CODE>")
        return {
            "version": client_version(cfg),
            "downloads": {b: f"{base}/download/{b.replace('-', '/', 1)}" for b in builds},
            "install": {**install_commands(base), "unix_code": keyed["unix"], "windows_code": keyed["windows"]},
        }

    # ------------------------------------------------------------- badge
    @app.get("/api/v1/badge.svg", tags=["widgets"], dependencies=[Auth])
    def badge(c: C, label: str = "vibecoded"):
        """Shields-style SVG badge, e.g. for a README (default range: today)."""
        total = c.engine.aggregate(c.time_range(), c.timeout_ms, **c.filters).total
        return Response(_badge_svg(label[:40], humanize(total / 1000, c.lang)), media_type="image/svg+xml",
                        headers={"Cache-Control": "max-age=300"})

    # ------------------------------------------------------------- website
    site = Path(__file__).resolve().parent.parent / "site"
    if (site / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=site / "assets"), name="assets")
        public_meta = ""
        if origin:
            org = {"@type": "Organization", "name": "vibetime", "url": origin + "/",
                   "@id": origin + "/#organization", "sameAs": ["https://github.com/gemeguardian/vibetime"]}
            product = {"@type": "SoftwareApplication", "name": "vibetime", "url": origin + "/",
                       "applicationCategory": "DeveloperApplication", "operatingSystem": "Linux, macOS, Windows",
                       "description": "Track AI coding agents’ active time and token usage by project.",
                       "publisher": {"@id": org["@id"]}}
            schema = json.dumps({"@context": "https://schema.org", "@graph": [org, product]}).replace("<", "&lt;")
            public_meta = f"""<link rel="canonical" href="{escape(origin)}/">
  <meta property="og:url" content="{escape(origin)}/">
  <meta property="og:type" content="website">
  <meta property="og:image" content="{escape(origin)}/assets/icon-512.png">
  <meta property="og:image:alt" content="vibetime">
  <meta name="twitter:card" content="summary">
  <script type="application/ld+json">{schema}</script>"""
        pages: dict[str, tuple[float, str]] = {}

        def page(name: str) -> Response:
            path = site / name
            mtime = max(f.stat().st_mtime for f in (path, *(site / "assets").iterdir()))
            cached = pages.get(name)
            if not cached or cached[0] != mtime:
                pages[name] = (mtime, render_page(site, path.read_text().replace("<!-- public-meta -->", public_meta), f"{__version__}-{int(mtime)}"))
            return Response(pages[name][1], media_type="text/html; charset=utf-8",
                            headers={"Cache-Control": "no-cache"})

        @app.get("/", include_in_schema=False)
        def site_index():
            return page("index.html")

        @app.get("/dashboard", include_in_schema=False)
        def site_dashboard():
            return page("dashboard.html")

        for route, name in (("/login", "login.html"), ("/account", "account.html"),
                            ("/activate", "activate.html"), ("/u/{login}", "profile.html")):
            app.get(route, include_in_schema=False)(_page_handler(page, name))

        @app.get("/favicon.ico", include_in_schema=False)
        def favicon():
            return FileResponse(site / "assets" / "favicon.ico", media_type="image/x-icon",
                                headers={"Cache-Control": "public, max-age=86400"})

    app.state.engine = st.engine
    return app


class AssetCache:
    """JS modules import each other without a version query, so browsers revalidate scripts and
    styles (cheap 304s via ETag); fonts and images may be cached for a day. (nginx can serve
    /assets/ itself with the same headers: deploy/nginx.conf.) A plain ASGI middleware: the
    @app.middleware kind costs every request an extra task and stream."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not path.startswith("/assets/"):
            return await self.app(scope, receive, send)
        value = "no-cache" if path.endswith((".js", ".css", ".svg")) else "public, max-age=86400"

        async def send_cached(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = value
            await send(message)

        await self.app(scope, receive, send_cached)


def serve_app(cfg: Config | None = None) -> FastAPI:
    """The app of one server process: `vibetime-server serve` builds it, with `[server] workers` > 1
    uvicorn calls this in every worker process. The owner's year of stats is warmed in the background."""
    import threading
    if not logging.getLogger().handlers:   # a worker process: the CLI configured only its parent
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = create_app(cfg)
    threading.Thread(target=app.state.engine.warm, args=(get_tz(app.state.vt.cfg.timezone),),
                     name="vt-warm", daemon=True).start()
    return app


def _page_handler(page, name: str):
    def handler():
        return page(name)
    handler.__name__ = "site_" + name.split(".")[0]
    return handler


def render_page(site: Path, html: str, version: str) -> str:
    """Stamp the asset version (cache busting) into a site page."""
    return html.replace("__V__", version)


def _too_many(wait: int) -> HTTPException:
    return HTTPException(429, f"too many events for this account, retry in {wait} s (nothing is lost: "
                              "the client keeps them queued)", headers={"Retry-After": str(wait)})


def _badge_svg(label: str, value: str) -> str:
    from html import escape
    lw = 6 * len(label) + 12
    vw = 7 * len(value) + 12
    w = lw + vw
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="20" role="img" '
        f'aria-label="{escape(label)}: {escape(value)}"><linearGradient id="s" x2="0" y2="100%">'
        f'<stop offset="0" stop-color="#bbb" stop-opacity=".1"/><stop offset="1" stop-opacity=".1"/>'
        f'</linearGradient><clipPath id="r"><rect width="{w}" height="20" rx="3" fill="#fff"/></clipPath>'
        f'<g clip-path="url(#r)"><rect width="{lw}" height="20" fill="#555"/>'
        f'<rect x="{lw}" width="{vw}" height="20" fill="#16a34a"/><rect width="{w}" height="20" fill="url(#s)"/></g>'
        f'<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11">'
        f'<text x="{lw / 2}" y="14">{escape(label)}</text><text x="{lw + vw / 2}" y="14">{escape(value)}</text></g></svg>'
    )
