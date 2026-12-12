"""OAuth 2.1 authorization server for the remote MCP (/mcp): Claude, ChatGPT and other chat apps connect
with "Sign in" instead of a key. Discovery (RFC 9728 + RFC 8414), dynamic client registration (RFC 7591),
authorization code + PKCE S256, refresh token rotation, revocation (RFC 7009)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from html import escape
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import Request
from starlette.datastructures import MutableHeaders
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..accounts import sha
from .auth_routes import message_page, page_shell

CORS = {"Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "authorization, content-type, mcp-session-id, mcp-protocol-version, x-api-key",
        "Access-Control-Expose-Headers": "mcp-session-id, www-authenticate",
        "Access-Control-Max-Age": "86400"}
CORS_PATHS = ("/oauth/register", "/oauth/token", "/oauth/revoke", "/mcp")


class OAuthCors:
    """Discovery, registration, tokens and /mcp are called by browser-based MCP clients too; they use
    bearer tokens (never cookies), so any origin is fine. A plain ASGI middleware (cheap for the
    requests it does not touch)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not (path.startswith("/.well-known/") or path in CORS_PATHS):
            return await self.app(scope, receive, send)
        if scope["method"] == "OPTIONS":
            return await Response(status_code=204, headers=CORS)(scope, receive, send)

        async def send_cors(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in CORS.items():
                    headers[k] = v
            await send(message)

        await self.app(scope, receive, send_cors)


SCOPE = "mcp"
GRANT_SCOPES = "mcp read ingest"
LOOPBACK = {"localhost", "127.0.0.1", "[::1]", "::1"}


def valid_redirect(uri: str) -> bool:
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    if u.fragment or not u.netloc and u.scheme in ("http", "https"):
        return False
    if u.scheme == "https":
        return True
    if u.scheme == "http":
        return (u.hostname or "") in LOOPBACK
    # native apps: private-use schemes like com.example.app:/callback (but never script-ish schemes)
    return bool(u.scheme) and "." in u.scheme and u.scheme not in ("javascript", "data", "vbscript", "file")


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def err(error: str, desc: str = "", status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, **({"error_description": desc} if desc else {})}, status_code=status,
                        headers={"Cache-Control": "no-store"})


async def form(request: Request) -> dict[str, str]:
    raw = (await request.body()).decode(errors="replace")
    if "json" in request.headers.get("content-type", ""):
        import json
        try:
            data = json.loads(raw or "{}")
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except ValueError:
            return {}
    return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}


def mount_oauth(app, st) -> None:
    accounts, gate = st.accounts, st.gate

    def metadata(request: Request) -> dict:
        base = gate.base_url(request)
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "revocation_endpoint": f"{base}/oauth/revoke",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "scopes_supported": [SCOPE],
            "authorization_response_iss_parameter_supported": True,
            "service_documentation": f"{base}/docs",
        }

    def resource_metadata(request: Request) -> dict:
        base = gate.base_url(request)
        return {"resource": f"{base}/mcp", "authorization_servers": [base], "scopes_supported": [SCOPE],
                "bearer_methods_supported": ["header"], "resource_name": "vibetime",
                "resource_documentation": f"{base}/docs"}

    def prm(request: Request):
        return JSONResponse(resource_metadata(request))

    def asm(request: Request):
        return JSONResponse(metadata(request))

    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        app.get(path, include_in_schema=False)(prm)
    for path in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/mcp",
                 "/.well-known/openid-configuration"):
        app.get(path, include_in_schema=False)(asm)

    app.add_middleware(OAuthCors)

    # ------------------------------------------------------------ registration
    @app.post("/oauth/register", include_in_schema=False)
    async def register(request: Request):
        if not gate.limiter.check(f"dcr:{gate.ip(request)}", 20, 3600):
            return err("slow_down", "too many registrations", 429)
        try:
            body = await request.json()
        except ValueError:
            return err("invalid_client_metadata", "JSON body expected")
        if not isinstance(body, dict):
            return err("invalid_client_metadata", "JSON object expected")
        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not uris or len(uris) > 10 or \
                not all(isinstance(u, str) and len(u) < 1000 and valid_redirect(u) for u in uris):
            return err("invalid_redirect_uri", "https (or http://localhost) redirect URIs required")
        method = body.get("token_endpoint_auth_method") or "none"
        if method not in ("none", "client_secret_post", "client_secret_basic"):
            return err("invalid_client_metadata", "unsupported token_endpoint_auth_method")
        name = str(body.get("client_name") or "")[:100] or urlsplit(uris[0]).hostname or "MCP client"
        meta = {k: body[k] for k in ("client_uri", "logo_uri", "software_id", "software_version")
                if isinstance(body.get(k), str)}
        meta["auth_method"] = method
        client_id, secret = accounts.register_client(name, uris, method != "none", meta)
        out = {"client_id": client_id, "client_id_issued_at": int(time.time()),
               "client_name": name, "redirect_uris": uris, "grant_types": ["authorization_code", "refresh_token"],
               "response_types": ["code"], "token_endpoint_auth_method": method, "scope": SCOPE}
        if secret:
            out["client_secret"] = secret
            out["client_secret_expires_at"] = 0
        return JSONResponse(out, status_code=201, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------ authorization
    def check_request(q: dict) -> tuple[dict | None, str | None, str | None]:
        """-> (client, redirect_uri, error to show to the user)."""
        client = accounts.oauth_client(q.get("client_id"))
        if not client:
            return None, None, "Неизвестное приложение (client_id)."
        redirect = q.get("redirect_uri") or (client["redirect_uris"][0] if len(client["redirect_uris"]) == 1 else "")
        if redirect not in client["redirect_uris"]:
            return client, None, "Адрес возврата не совпадает с зарегистрированным."
        return client, redirect, None

    def back(redirect: str, request: Request, **params) -> RedirectResponse:
        params["iss"] = gate.base_url(request)
        sep = "&" if "?" in redirect else "?"
        return RedirectResponse(redirect + sep + urlencode({k: v for k, v in params.items() if v}), 302)

    PASS = ("response_type", "client_id", "redirect_uri", "code_challenge", "code_challenge_method", "state",
            "scope", "resource")

    @app.get("/oauth/authorize", include_in_schema=False)
    def authorize(request: Request):
        q = dict(request.query_params)
        client, redirect, problem = check_request(q)
        if problem:
            return message_page("Не удалось подключить приложение", escape(problem), 400)
        if q.get("response_type") != "code":
            return back(redirect, request, error="unsupported_response_type", state=q.get("state"))
        if not q.get("code_challenge") or q.get("code_challenge_method") != "S256":
            return back(redirect, request, error="invalid_request", error_description="PKCE S256 is required",
                        state=q.get("state"))
        p = gate.session(request)
        if not p:
            nxt = "/oauth/authorize?" + request.url.query
            return RedirectResponse("/login?" + urlencode({"next": nxt}), 302)
        u = p.user
        host = urlsplit(redirect).hostname or redirect
        hidden = "".join(f'<input type="hidden" name="{k}" value="{escape(q[k])}">' for k in PASS if q.get(k))
        avatar = (f'<img class="av" src="{escape(u["avatar_url"])}" alt="">' if u.get("avatar_url") else "")
        body = f"""
<div class="card gate consent">
  <div class="gate-mark"><span class="logo" data-logo></span></div>
  <h1 class="h2">Подключить {escape(client['name'] or 'приложение')}?</h1>
  <p class="muted">Приложение с <b>{escape(host)}</b> получит доступ к вашей статистике vibetime через MCP:
  время, агенты, модели, проекты и сессии. Работа в чате тоже будет учитываться.</p>
  <div class="who">{avatar}<span>Вы вошли как <b>{escape(u['login'])}</b></span></div>
  <form method="post" action="/oauth/authorize">
    {hidden}
    <input type="hidden" name="csrf" value="{accounts.csrf(p, 'oauth:' + client['client_id'])}">
    <button class="btn btn-primary" name="decision" value="allow">Разрешить</button>
    <button class="btn btn-tonal" name="decision" value="deny">Отмена</button>
  </form>
  <p class="hint">Отключить можно в любой момент на странице <a href="/account">аккаунта</a>.</p>
</div>"""
        return HTMLResponse(page_shell("Подключение приложения", body),
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                     "Content-Security-Policy": "frame-ancestors 'none'"})

    @app.post("/oauth/authorize", include_in_schema=False)
    async def authorize_post(request: Request):
        q = await form(request)
        client, redirect, problem = check_request(q)
        if problem:
            return message_page("Не удалось подключить приложение", escape(problem), 400)
        p = gate.session(request)
        if not p:
            return message_page("Сессия истекла", "Войдите и подключите приложение заново.", 401)
        want = accounts.csrf(p, "oauth:" + client["client_id"])
        origin = request.headers.get("origin")
        if not hmac.compare_digest(q.get("csrf", ""), want) or \
                (origin and origin != "null" and origin.rstrip("/") != gate.base_url(request)):
            return message_page("Запрос отклонён", "Попробуйте подключить приложение ещё раз.", 403)
        if q.get("decision") != "allow":
            return back(redirect, request, error="access_denied", state=q.get("state"))
        if not q.get("code_challenge") or q.get("code_challenge_method") != "S256":
            return back(redirect, request, error="invalid_request", state=q.get("state"))
        code = accounts.new_oauth_code(client["client_id"], p.uid, redirect, q["code_challenge"], GRANT_SCOPES,
                                       q.get("resource"))
        return back(redirect, request, code=code, state=q.get("state"))

    # ------------------------------------------------------------ tokens
    def client_auth(request: Request, q: dict) -> tuple[dict | None, JSONResponse | None]:
        cid, secret = q.get("client_id"), q.get("client_secret")
        authz = request.headers.get("authorization", "")
        if authz.lower().startswith("basic "):
            try:
                from urllib.parse import unquote
                raw = base64.b64decode(authz[6:]).decode()
                cid, _, secret = raw.partition(":")
                cid, secret = unquote(cid), unquote(secret)
            except Exception:
                return None, err("invalid_client", status=401)
        client = accounts.oauth_client(cid)
        if not client:
            return None, err("invalid_client", "unknown client", 401)
        if client["secret_hash"] and not (secret and hmac.compare_digest(sha(secret), client["secret_hash"])):
            return None, err("invalid_client", "bad client secret", 401)
        return client, None

    @app.post("/oauth/token", include_in_schema=False)
    async def token(request: Request):
        if not gate.limiter.check(f"otok:{gate.ip(request)}", 120, 600):
            return err("slow_down", status=429)
        q = await form(request)
        client, problem = client_auth(request, q)
        if problem:
            return problem
        grant = q.get("grant_type")
        if grant == "authorization_code":
            row = accounts.use_oauth_code(q.get("code", ""))
            if not row or row["client_id"] != client["client_id"]:
                return err("invalid_grant", "the code is invalid, used or expired")
            if q.get("redirect_uri") and q["redirect_uri"] != row["redirect_uri"]:
                return err("invalid_grant", "redirect_uri mismatch")
            verifier = q.get("code_verifier", "")
            if not (43 <= len(verifier) <= 128) or not hmac.compare_digest(s256(verifier), row["challenge"]):
                return err("invalid_grant", "PKCE verification failed")
            user = accounts.user(row["user_id"])
            if not user or user["disabled"]:
                return err("invalid_grant", "account disabled")
            res = accounts.oauth_grant(user["id"], client, row["scope"] or GRANT_SCOPES)
        elif grant == "refresh_token":
            res = accounts.oauth_refresh(q.get("refresh_token", ""), client["client_id"])
            if not res:
                return err("invalid_grant", "the refresh token is invalid or revoked")
        else:
            return err("unsupported_grant_type")
        return JSONResponse(res, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    @app.post("/oauth/revoke", include_in_schema=False)
    async def revoke(request: Request):
        q = await form(request)
        client, problem = client_auth(request, q)
        if problem:
            return problem
        accounts.revoke_secret(q.get("token", ""))
        return Response(status_code=200)
