"""GitHub OAuth (web flow with PKCE). Only the public profile is read (no scopes besides read:user)."""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.parse
import urllib.request

AUTHORIZE = "https://github.com/login/oauth/authorize"
TOKEN = "https://github.com/login/oauth/access_token"
USER = "https://api.github.com/user"
UA = "vibetime"


class GitHubError(Exception):
    pass


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def authorize_url(client_id: str, redirect_uri: str, state: str, verifier: str) -> str:
    return AUTHORIZE + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "scope": "read:user", "state": state,
        "code_challenge": challenge(verifier), "code_challenge_method": "S256", "allow_signup": "true"})


def _json(req: urllib.request.Request) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except Exception as e:  # network, HTTP error, bad JSON
        raise GitHubError(str(e)) from e


def exchange_code(client_id: str, client_secret: str, code: str, verifier: str, redirect_uri: str) -> str:
    body = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret, "code": code,
                                   "code_verifier": verifier, "redirect_uri": redirect_uri}).encode()
    data = _json(urllib.request.Request(TOKEN, data=body, headers={
        "Accept": "application/json", "User-Agent": UA}))
    if not data.get("access_token"):
        raise GitHubError(data.get("error_description") or data.get("error") or "no access token")
    return data["access_token"]


def fetch_user(token: str) -> dict:
    data = _json(urllib.request.Request(USER, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": UA}))
    if not data.get("id") or not data.get("login"):
        raise GitHubError("unexpected user payload")
    return {"id": int(data["id"]), "login": str(data["login"]), "name": data.get("name"),
            "avatar_url": data.get("avatar_url")}
