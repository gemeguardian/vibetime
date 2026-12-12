"""Accounts over HTTP: GitHub login, browser sessions, account page API, device login for the client."""

import os
import sqlite3
import tempfile
import time
from html import escape
from typing import Annotated
from urllib.parse import quote

from fastapi import Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .. import __version__, github
from ..abuse import public_flags
from ..accounts import DEVICE_CODE_TTL, DEVICE_INTERVAL, ENROLL_TTL, Principal, now_ms
from ..installers import install_commands
from ..timeutil import get_tz, resolve_range
from .security import COOKIE

TOKEN_KINDS_UI = ("device", "api", "mcp", "refresh")


def user_out(u: dict) -> dict:
    return {"id": u["id"], "login": u["login"], "name": u["name"], "avatar_url": u["avatar_url"],
            "timezone": u["timezone"], "public": bool(u["public"]), "is_admin": bool(u["is_admin"]),
            "github": bool(u["github_id"]), "created_at": u["created_at"], "last_login_at": u["last_login_at"]}


def token_out(t: dict) -> dict:
    import json
    return {"id": t["id"], "kind": "app" if t["kind"] == "refresh" else t["kind"], "name": t["name"],
            "hint": t["hint"] if t["kind"] not in ("refresh",) else None, "scopes": t["scopes"].split(),
            "created_at": t["created_at"], "last_used_at": t["last_used_at"], "last_ip": t["last_ip"],
            "expires_at": t["expires_at"], "meta": json.loads(t["meta"]) if t["meta"] else {}}


def safe_next(url: str | None, default: str = "/dashboard") -> str:
    if not url or not url.startswith("/") or url.startswith("//") or "\\" in url or len(url) > 2000:
        return default
    return url


def message_page(title: str, text: str, status: int = 400, link: tuple[str, str] = ("/", "На главную")) -> HTMLResponse:
    return HTMLResponse(page_shell(title, f"""
<div class="card gate">
  <div class="gate-mark"><span class="logo" data-logo></span></div>
  <h1 class="h2">{escape(title)}</h1>
  <p class="muted">{text}</p>
  <a class="btn btn-tonal" href="{escape(link[0])}">{escape(link[1])}</a>
</div>"""), status_code=status)


def page_shell(title: str, body: str) -> str:
    v = f"{__version__}-{int(time.time() // 3600)}"
    return f"""<!doctype html>
<html lang="ru" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · vibetime</title>
  <meta name="robots" content="noindex">
  <link rel="icon" href="/assets/favicon.svg?v={v}" type="image/svg+xml">
  <link rel="stylesheet" href="/assets/tokens.css?v={v}">
  <link rel="stylesheet" href="/assets/site.css?v={v}">
  <link rel="stylesheet" href="/assets/dashboard.css?v={v}">
  <link rel="stylesheet" href="/assets/account.css?v={v}">
  <script>try{{var t=localStorage.getItem("vt-theme")||"auto";if(t==="auto")t=matchMedia("(prefers-color-scheme: light)").matches?"light":"dark";document.documentElement.dataset.theme=t}}catch(e){{}}</script>
  <script type="module" src="/assets/plain.js?v={v}"></script>
</head>
<body>
<header class="nav topbar"><div class="wrap">
  <a class="brand" href="/" aria-label="vibetime"><span class="logo" data-logo></span><span class="bn">vibetime</span></a>
  <div class="right"><button class="btn btn-ghost btn-icon" data-theme-toggle></button></div>
</div></header>
<main class="wrap">{body}</main>
</body>
</html>"""


def mount_auth(app, st) -> None:
    cfg, accounts, gate, tenants = st.cfg, st.accounts, st.gate, st.tenants
    acfg = cfg.auth

    # ------------------------------------------------------------ dependencies
    def account(request: Request) -> Principal:
        p = gate.resolve(request, allow_public=False)
        if not p:
            raise HTTPException(401, "sign in first", headers={"WWW-Authenticate": "Bearer"})
        if not p.can("account"):
            raise HTTPException(403, "this token cannot manage the account")
        return p

    def any_token(request: Request) -> Principal:
        p = gate.resolve(request, allow_public=False)
        if not p:
            raise HTTPException(401, "invalid or missing token", headers={"WWW-Authenticate": "Bearer"})
        return p

    Acc = Annotated[Principal, Depends(account)]

    def set_cookie(resp, request: Request, secret: str) -> None:
        resp.set_cookie(COOKIE, secret, max_age=365 * 86400, httponly=True, samesite="lax",
                        secure=gate.secure_cookies(request), path="/")

    def login(request: Request, uid: int, method: str, next_url: str):
        secret = accounts.create_session(uid, gate.ip(request), request.headers.get("user-agent"), method)
        resp = RedirectResponse(next_url, status_code=303)
        set_cookie(resp, request, secret)
        return resp

    def signup_allowed(gh_login: str) -> bool:
        if acfg.signup == "open":
            return True
        if acfg.signup == "allowlist":
            return gh_login.lower() in {x.lower() for x in acfg.allow}
        return False

    # ------------------------------------------------------------ login
    @app.get("/auth/config", tags=["account"])
    def auth_config(request: Request):
        """How one can sign in here, and who is signed in (browser session)."""
        p = gate.session(request)
        return {"github": acfg.github, "key_login": acfg.legacy_key, "signup": acfg.signup,
                "user": user_out(p.user) if p else None}

    @app.get("/auth/github", include_in_schema=False)
    def auth_github(request: Request, next: str | None = None):
        if not acfg.github:
            return message_page("Вход через GitHub не настроен",
                                "Владелец сервера ещё не подключил GitHub OAuth App.", 404, ("/login", "Назад"))
        gate.rate(request, "gh", 30, 600)
        state, verifier = accounts.new_login_state(safe_next(next))
        redirect = gate.base_url(request) + "/auth/github/callback"
        return RedirectResponse(github.authorize_url(acfg.github_client_id, redirect, state, verifier), 302)

    @app.get("/auth/github/callback", include_in_schema=False)
    async def auth_github_callback(request: Request, code: str | None = None, state: str | None = None,
                                   error: str | None = None):
        back = ("/login", "Попробовать снова")
        if error:
            return message_page("Вход отменён", "GitHub не подтвердил вход.", 400, back)
        row = accounts.pop_login_state(state or "")
        if not row or not code:
            return message_page("Ссылка входа устарела", "Начните вход заново.", 400, back)
        redirect = gate.base_url(request) + "/auth/github/callback"
        try:
            token = await run_in_threadpool(github.exchange_code, acfg.github_client_id,
                                            acfg.github_client_secret, code, row["verifier"], redirect)
            gh = await run_in_threadpool(github.fetch_user, token)
        except github.GitHubError:
            return message_page("GitHub недоступен", "Не получилось проверить вход, попробуйте ещё раз.", 502, back)
        current = gate.session(request)
        owner = accounts.owner()
        user = accounts.by_github(gh["id"])
        if user:
            if user["disabled"]:
                return message_page("Аккаунт отключён", "Обратитесь к владельцу сервера.", 403)
            user = accounts.link_github(user["id"], gh)
        elif current and not current.user["github_id"]:      # linking GitHub to the signed-in account
            user = accounts.link_github(current.uid, gh)
        elif acfg.owner and gh["login"].lower() == acfg.owner.lower() and not owner["github_id"]:
            user = accounts.link_github(owner["id"], gh)
        elif signup_allowed(gh["login"]):
            user = accounts.create_user(gh)
            accounts.update_user(user["id"], timezone=cfg.timezone)
        else:
            return message_page("Регистрация закрыта",
                                f"Аккаунт <b>{escape(gh['login'])}</b> не в списке приглашённых этого сервера.",
                                403)
        return login(request, user["id"], "github", row["next"] or "/dashboard")

    @app.post("/auth/key", tags=["account"])
    def auth_key(request: Request, body: dict = Body(...)):
        """Browser sign-in with the server key (the owner; works while `[auth] legacy_key` is on)."""
        gate.rate(request, "keylogin", 10, 600)
        key = str(body.get("key") or "").strip()
        if not gate.legacy(key):
            raise HTTPException(401, "wrong key")
        secret = accounts.create_session(1, gate.ip(request), request.headers.get("user-agent"), "key")
        resp = JSONResponse({"ok": True, "user": user_out(accounts.owner())})
        set_cookie(resp, request, secret)
        return resp

    @app.post("/auth/logout", tags=["account"])
    def auth_logout(request: Request):
        p = gate.session(request)
        if p:
            gate.check_csrf(request)
            accounts.end_session(p.uid, p.session_id)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ------------------------------------------------------------ profile
    @app.get("/api/v1/me", tags=["account"])
    def me(request: Request, p: Annotated[Principal, Depends(any_token)]):
        base = gate.base_url(request)
        u = p.user
        return {"user": user_out(u), "auth": {"kind": p.kind, "scopes": sorted(p.scopes)},
                "profile_url": f"{base}/u/{quote(u['login'])}",
                "badge_url": f"{base}/api/v1/badge.svg?user={quote(u['login'])}&range=last_30_days",
                "timezone": u["timezone"] or cfg.timezone, "owner": u["id"] == 1}

    @app.patch("/api/v1/me", tags=["account"])
    def me_update(p: Acc, body: dict = Body(...)):
        fields = {}
        if "timezone" in body:
            tz = str(body["timezone"] or "").strip()
            if tz:
                get_tz(tz)   # ValueError -> 422
            fields["timezone"] = tz or None
        if "public" in body:
            fields["public"] = 1 if body["public"] else 0
        user = accounts.update_user(p.uid, **fields)
        tenants.get(user)   # picks up a new timezone
        return {"user": user_out(user)}

    @app.get("/api/v1/profile/{login}", tags=["account"])
    def public_profile(login: str):
        """Public profile card (only when the user made it public). `flags`: days of the last year that
        look farmed rather than worked (marks only, the stats are not changed)."""
        u = accounts.by_login(login)
        if not u or not u["public"] or u["disabled"]:
            raise HTTPException(404, "no public profile with this name")
        t = tenants.get(u)
        tz = get_tz(t.cfg.timezone)
        year = resolve_range("last_year", tz)
        return {"login": u["login"], "name": u["name"], "avatar_url": u["avatar_url"],
                "since": u["created_at"], "timezone": u["timezone"] or cfg.timezone,
                "flags": public_flags(st.flags.get(u["id"], t.engine, tz, year.start, year.end))}

    # ------------------------------------------------------------ tokens
    @app.get("/api/v1/account/tokens", tags=["account"])
    def tokens(p: Acc):
        """Devices, API keys, MCP keys and connected apps (OAuth)."""
        rows = [t for t in accounts.tokens(p.uid) if t["kind"] in TOKEN_KINDS_UI]
        out = {"devices": [], "keys": [], "mcp": [], "apps": []}
        for t in rows:
            out[{"device": "devices", "api": "keys", "mcp": "mcp", "refresh": "apps"}[t["kind"]]].append(token_out(t))
        out["current"] = p.token_id
        return out

    @app.post("/api/v1/account/tokens", tags=["account"])
    def token_create(request: Request, p: Acc, body: dict = Body(...)):
        """New API key (kind=api, read-only unless scopes include ingest) or MCP key (kind=mcp).
        The secret is returned once."""
        kind = body.get("kind")
        if kind not in ("api", "mcp"):
            raise HTTPException(422, "kind must be api or mcp")
        if len([t for t in accounts.tokens(p.uid) if t["kind"] == kind]) >= 50:
            raise HTTPException(429, "too many keys, revoke some first")
        scopes = None
        if kind == "api":
            scopes = {"read"} | ({"ingest"} if "ingest" in (body.get("scopes") or []) else set())
        name = str(body.get("name") or ("API key" if kind == "api" else "MCP"))[:80]
        secret, tid = accounts.issue(p.uid, kind, name=name, scopes=scopes)
        base = gate.base_url(request)
        res = {"id": tid, "token": secret, "kind": kind, "name": name}
        if kind == "mcp":
            res["mcp_url"] = f"{base}/mcp"
            res["mcp_url_with_key"] = f"{base}/mcp?key={secret}"
        return res

    @app.delete("/api/v1/account/tokens/{token_id}", tags=["account"])
    def token_revoke(token_id: int, p: Acc):
        if not accounts.revoke(p.uid, token_id):
            raise HTTPException(404, "no such token")
        return {"ok": True}

    @app.post("/api/v1/account/enroll", tags=["account"])
    def enroll_code(request: Request, p: Acc):
        """A one-time install code (1 hour) for the one-line installer: the machine gets its own token."""
        code, _ = accounts.issue(p.uid, "enroll", name="install", scopes=set(), ttl_ms=ENROLL_TTL)
        return {"code": code, "expires_at": now_ms() + ENROLL_TTL,
                **install_commands(gate.base_url(request), code)}

    # ------------------------------------------------------------ browser sessions
    @app.get("/api/v1/account/logins", tags=["account"])
    def logins(p: Acc):
        return {"data": [{**s, "current": s["id"] == p.session_id} for s in accounts.sessions(p.uid)]}

    @app.delete("/api/v1/account/logins/{session_id}", tags=["account"])
    def logout_one(session_id: int, p: Acc):
        if not accounts.end_session(p.uid, session_id):
            raise HTTPException(404, "no such login")
        return {"ok": True}

    @app.delete("/api/v1/account/logins", tags=["account"])
    def logout_others(p: Acc):
        return {"ok": True, "ended": accounts.end_other_sessions(p.uid, p.session_id)}

    # ------------------------------------------------------------ export / delete
    @app.get("/api/v1/account/export", tags=["account"])
    def export(p: Acc):
        """All your activity as an SQLite database file."""
        t = tenants.get(p.user)
        fd, path = tempfile.mkstemp(prefix="vibetime-export-", suffix=".db", dir=cfg.data_dir)
        os.close(fd)
        dst = sqlite3.connect(path)
        try:
            src = sqlite3.connect(t.db.path)
            src.backup(dst)
            src.close()
        finally:
            dst.close()
        name = f"vibetime-{p.user['login']}-{time.strftime('%Y%m%d')}.db"
        return FileResponse(path, media_type="application/vnd.sqlite3", filename=name,
                            background=BackgroundTask(os.unlink, path))

    @app.delete("/api/v1/account", tags=["account"])
    def delete_account(request: Request, p: Acc, body: dict = Body(...)):
        """Deletes the account, all tokens and all activity. Body: {"confirm": "<login>"}."""
        if p.uid == 1:
            raise HTTPException(403, "the server owner cannot delete the account")
        if str(body.get("confirm") or "").lower() != p.user["login"].lower():
            raise HTTPException(422, "confirm with your login")
        t = tenants.get(p.user)
        path = t.db.path
        tenants.forget(p.uid)
        accounts.delete_user(p.uid)
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(f"{path}{suffix}")
            except OSError:
                pass
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ------------------------------------------------------------ device login (vibetime login)
    @app.post("/api/v1/device/code", tags=["device"])
    def device_code(request: Request, body: dict = Body(default={})):
        """Starts `vibetime login`: the user confirms the code at /activate in a browser."""
        gate.rate(request, "devcode", 20, 600)
        secret, user_code = accounts.new_device_code(body.get("machine"), body.get("os"), body.get("version"),
                                                     gate.ip(request))
        base = gate.base_url(request)
        return {"device_code": secret, "user_code": user_code, "verification_uri": f"{base}/activate",
                "verification_uri_complete": f"{base}/activate?code={user_code}",
                "expires_in": DEVICE_CODE_TTL // 1000, "interval": DEVICE_INTERVAL}

    @app.post("/api/v1/device/token", tags=["device"])
    def device_token(request: Request, body: dict = Body(...)):
        gate.rate(request, "devpoll", 120, 600)
        status, res = accounts.poll_device(str(body.get("device_code") or ""))
        if status != "ok":
            return JSONResponse({"error": status}, status_code=400)
        return {"access_token": res["token"], "token_type": "Bearer", "user": res["user"]["login"]}

    @app.get("/api/v1/device/info", tags=["device"])
    def device_info(p: Acc, code: str):
        row = accounts.device_by_user_code(code)
        if not row or row["status"] != "pending":
            raise HTTPException(404, "the code is wrong or expired")
        return {"user_code": row["user_code"], "machine": row["machine"], "os": row["os"],
                "version": row["version"], "ip": row["ip"], "created_at": row["created_at"],
                "expires_at": row["expires_at"]}

    @app.post("/api/v1/device/approve", tags=["device"])
    def device_approve(p: Acc, body: dict = Body(...)):
        if not accounts.decide_device(str(body.get("code") or ""), p.uid, bool(body.get("approve", True))):
            raise HTTPException(404, "the code is wrong or expired")
        return {"ok": True}

    @app.post("/api/v1/device/enroll", tags=["device"])
    def device_enroll(request: Request, body: dict = Body(...)):
        """Exchanges a one-time install code (vte_...) for this machine's own token."""
        gate.rate(request, "enroll", 20, 600)
        res = accounts.enroll(str(body.get("code") or ""), body.get("machine"), body.get("os"), body.get("version"))
        if not res:
            raise HTTPException(401, "the install code is wrong, used or expired; get a new one on the account page")
        return {"access_token": res["token"], "token_type": "Bearer", "user": res["user"]["login"]}

    @app.post("/api/v1/device/logout", tags=["device"])
    def device_logout(p: Annotated[Principal, Depends(any_token)]):
        """Revokes the calling device token (`vibetime logout`)."""
        if p.kind != "device" or not p.token_id:
            raise HTTPException(422, "not a device token")
        accounts.revoke(p.uid, p.token_id)
        return {"ok": True}
