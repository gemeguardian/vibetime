"""Who is calling: API tokens, the legacy server key, browser sessions (cookie) or public profiles."""
from __future__ import annotations

import base64
import re
import hmac
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from ..accounts import SCOPES, Accounts, Limiter, Principal
from ..agents import CUSTOM_AGENTS
from ..timeutil import duration_obj
from ..config import Config
from ..tenants import Tenants

COOKIE = "vt_session"
TOKEN_KINDS = ("device", "api", "mcp", "oauth")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# what a public profile (?user=<login>) may read; projects and machines are blanked
PUBLIC_PATHS = {"/api/v1/stats", "/api/v1/stats/today", "/api/v1/summaries", "/api/v1/calendar",
                "/api/v1/streaks", "/api/v1/insights/hours", "/api/v1/badge.svg", "/api/v1/agents",
                "/api/v1/languages", "/api/v1/models", "/api/v1/status_bar/today"}
PRIVATE_KEYS = {"projects": [], "machines": [], "project": None, "machine": None, "project_root": None}


def _public_agents(items: list) -> list:
    """Private agents are not named publicly, but their time stays: one "private" row, so the shares add up."""
    hidden = [a for a in items if isinstance(a, dict) and a.get("name") in CUSTOM_AGENTS]
    out = [scrub(a) for a in items if not (isinstance(a, dict) and a.get("name") in CUSTOM_AGENTS)]
    if hidden:
        sec = sum(a.get("total_seconds") or 0 for a in hidden)
        lang = "ru" if re.search("[а-яё]", str(hidden[0].get("text") or ""), re.I) else "en"
        out.append({**duration_obj(sec, lang), "name": "private", "label": "private",
                    "percent": round(sum(a.get("percent") or 0 for a in hidden), 2)})
        out.sort(key=lambda a: -(a.get("total_seconds") or 0) if isinstance(a, dict) else 0)
    return out


def scrub(v):
    """Public view of a stats payload: no project or machine names, private agents folded into one row."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k in PRIVATE_KEYS:
                out[k] = PRIVATE_KEYS[k]
            elif k == "agents" and isinstance(x, list):
                out[k] = _public_agents(x)
            else:
                out[k] = scrub(x)
        return out
    if isinstance(v, list):
        return [scrub(x) for x in v]
    return v


class Gate:
    def __init__(self, cfg: Config, accounts: Accounts, tenants: Tenants):
        self.cfg = cfg
        self.accounts = accounts
        self.tenants = tenants
        self.limiter = Limiter()

    # ------------------------------------------------------------ helpers
    @staticmethod
    def ip(request: Request) -> str | None:
        return request.headers.get("x-real-ip") or (request.client.host if request.client else None)

    def base_url(self, request: Request) -> str:
        if self.cfg.public_url:
            return self.cfg.public_url
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
        return f"{proto}://{host}"

    def secure_cookies(self, request: Request) -> bool:
        return self.base_url(request).startswith("https://")

    def rate(self, request: Request, bucket: str, limit: int, window_s: float) -> None:
        if not self.limiter.check(f"{bucket}:{self.ip(request)}", limit, window_s):
            raise HTTPException(429, "too many requests, try again later", headers={"Retry-After": str(int(window_s))})

    @staticmethod
    def credentials(request: Request, query_keys: tuple[str, ...] = ("api_key",)) -> str | None:
        supplied = request.headers.get("x-api-key")
        authz = request.headers.get("authorization", "")
        if not supplied and authz:
            scheme, _, token = authz.partition(" ")
            if scheme.lower() == "bearer":
                supplied = token.strip()
            elif scheme.lower() == "basic":  # WakaTime-style: base64(api_key)
                try:
                    supplied = base64.b64decode(token).decode().split(":")[0]
                except Exception:
                    supplied = ""
        if not supplied:
            for k in query_keys:
                if request.query_params.get(k):
                    supplied = request.query_params[k]
                    break
        return supplied

    def legacy(self, secret: str) -> bool:
        return bool(self.cfg.auth.legacy_key and self.cfg.api_key and secret
                    and hmac.compare_digest(secret.encode(), self.cfg.api_key.encode()))

    def from_secret(self, secret: str, ip: str | None, legacy: bool = True) -> Principal | None:
        if legacy and self.legacy(secret):
            owner = self.accounts.owner()
            return Principal(owner, "legacy", frozenset(SCOPES["legacy"])) if not owner["disabled"] else None
        row = self.accounts.token(secret, TOKEN_KINDS)
        if not row:
            return None
        p = self.accounts.principal_for_token(row)
        if p:
            self.accounts.touch_token(row, ip)
        return p

    def session(self, request: Request) -> Principal | None:
        secret = request.cookies.get(COOKIE)
        return self.accounts.session(secret, self.ip(request)) if secret else None

    def public(self, request: Request) -> Principal | None:
        login = request.query_params.get("user")
        if login is not None:
            user = self.accounts.by_login(login)
            if not user or not user["public"] or user["disabled"]:
                raise HTTPException(404, "no public profile with this name")
            if request.url.path not in PUBLIC_PATHS and not request.url.path.startswith("/api/v1/stats/"):
                raise HTTPException(404, "not available on public profiles")
            return Principal(user, "public", frozenset(SCOPES["public"]))
        if self.cfg.public_endpoints:
            return Principal(self.accounts.owner(), "legacy", frozenset({"read"}))
        return None

    def check_csrf(self, request: Request) -> None:
        """Cookie-authenticated writes must come from our own pages."""
        if request.method in SAFE_METHODS:
            return
        if request.headers.get("x-requested-with") != "vibetime":
            raise HTTPException(403, "missing X-Requested-With: vibetime")
        origin = request.headers.get("origin")
        if origin and origin != "null":
            want = urlsplit(self.base_url(request))
            got = urlsplit(origin)
            if (got.scheme, got.netloc) != (want.scheme, want.netloc):
                raise HTTPException(403, "cross-origin request")

    # ------------------------------------------------------------ resolution
    def resolve(self, request: Request, query_keys: tuple[str, ...] = ("api_key",),
                allow_public: bool = True) -> Principal | None:
        internal = request.scope.get("vt_principal")
        if internal is not None:
            return internal
        if allow_public and request.method in SAFE_METHODS and request.query_params.get("user") is not None:
            return self.public(request)
        secret = self.credentials(request, query_keys)
        if secret:
            ip = self.ip(request)
            key = f"authfail:{ip}"
            # Tokens are random (256 bits) and are checked even while the address is blocked: guessing
            # one is hopeless anyway, and behind a proxy many users share one address, where a single
            # client with a revoked token would otherwise lock everybody out. The legacy key may be a
            # weak hand-picked one: it stays behind the limit.
            blocked = self.limiter.blocked(key, 30, 300)
            p = self.from_secret(secret, ip, legacy=not blocked)
            if p:
                return p
            if blocked:
                raise HTTPException(429, "too many failed attempts, try again later",
                                    headers={"Retry-After": "300"})
            self.limiter.check(key, 30, 300)
            raise HTTPException(401, "invalid or missing API key", headers={"WWW-Authenticate": "Bearer"})
        p = self.session(request)
        if p:
            self.check_csrf(request)
            return p
        if allow_public and request.method in SAFE_METHODS:
            return self.public(request)
        return None

    def require(self, request: Request, scope: str, allow_public: bool = True) -> Principal:
        p = self.resolve(request, allow_public=allow_public)
        if not p:
            raise HTTPException(401, "invalid or missing API key", headers={"WWW-Authenticate": "Bearer"})
        if not p.can(scope):
            raise HTTPException(403, f"this token lacks the '{scope}' permission")
        return p
