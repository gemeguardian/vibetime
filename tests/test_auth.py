"""Accounts: GitHub login (mocked), sessions, tokens, user isolation, device login, OAuth for MCP."""
import base64
import hashlib
import time
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from vibetime import github
from vibetime.api import create_app
from vibetime.config import AuthConfig, Config

BASE = "https://vt.test"
XH = {"X-Requested-With": "vibetime"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = Config(database=tmp_path / "vt.db", api_key="master-key", dist_dir=tmp_path / "dist", public_url=BASE,
                 auth=AuthConfig(github_client_id="cid", github_client_secret="csec", owner="boss",
                                 signup="allowlist", allow=["alice", "bob"]))
    who = {}
    monkeypatch.setattr(github, "exchange_code", lambda *a: "gh-token")
    monkeypatch.setattr(github, "fetch_user", lambda tok: dict(who))
    app = create_app(cfg)

    def client():
        return TestClient(app, base_url=BASE)

    def gh_login(c, user: dict, next_url="/dashboard"):
        r = c.get("/auth/github", params={"next": next_url}, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith(github.AUTHORIZE)
        q = parse_qs(urlsplit(r.headers["location"]).query)
        assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == [BASE + "/auth/github/callback"]
        who.clear()
        who.update(user)
        return c.get("/auth/github/callback", params={"code": "x", "state": q["state"][0]}, follow_redirects=False)

    return cfg, app, client, gh_login


def events(agent="claude-code", project="/home/me/proj", minutes=10):
    now = int(time.time() * 1000)
    sid = uuid.uuid4().hex
    evs = [{"id": uuid.uuid4().hex, "ts": now - minutes * 60_000 + i * 60_000, "agent": agent, "session": sid,
            "type": "prompt" if i == 0 else ("turn_end" if i == minutes else "tool"), "cwd": project, "project": project,
            "file": f"{project}/main.py" if 0 < i < minutes else None, "tool": "Edit" if 0 < i < minutes else None}
           for i in range(minutes + 1)]
    return {"client": {"machine": "box", "version": "0.3.0"}, "events": [{k: v for k, v in e.items() if v} for e in evs]}


def total(c, **kw):
    return c.get("/api/v1/stats", params={"range": "today"}, **kw).json()["total_seconds"]


def test_github_login_signup_policy(env):
    cfg, app, client, gh_login = env
    c = client()
    assert c.get("/auth/config").json() == {"github": True, "key_login": True, "signup": "allowlist", "user": None}
    # not invited
    r = gh_login(c, {"id": 99, "login": "mallory"})
    assert r.status_code == 403 and "vt_session" not in r.cookies
    # bad state
    assert c.get("/auth/github/callback", params={"code": "x", "state": "nope"}).status_code == 400
    # owner by configured login gets user 1 (the original database)
    r = gh_login(c, {"id": 1, "login": "Boss", "name": "The Boss", "avatar_url": "https://a/b.png"}, "/account")
    assert r.status_code == 303 and r.headers["location"] == "/account"
    me = c.get("/api/v1/me").json()
    assert me["user"]["id"] == 1 and me["user"]["login"] == "Boss" and me["owner"] and me["auth"]["kind"] == "session"
    # open redirect is refused
    assert gh_login(client(), {"id": 1, "login": "Boss"}, "//evil.com").headers["location"] == "/dashboard"
    # invited user gets a new account; a second login finds it by GitHub id even after a rename
    a = client()
    gh_login(a, {"id": 2, "login": "alice"})
    assert a.get("/api/v1/me").json()["user"]["id"] == 2
    a2 = client()
    gh_login(a2, {"id": 2, "login": "alice-renamed"})
    assert a2.get("/api/v1/me").json()["user"] | {} and a2.get("/api/v1/me").json()["user"]["login"] == "alice-renamed"
    # a third GitHub login named like the owner does not steal the owner account
    assert gh_login(client(), {"id": 3, "login": "boss"}).status_code == 403
    cfg.auth.signup = "closed"
    assert gh_login(client(), {"id": 4, "login": "bob"}).status_code == 403
    cfg.auth.signup = "open"
    assert gh_login(client(), {"id": 5, "login": "zed"}).status_code == 303


def test_key_login_link_github_and_logout(env):
    cfg, app, client, gh_login = env
    c = client()
    assert c.post("/auth/key", json={"key": "wrong"}).status_code == 401
    r = c.post("/auth/key", json={"key": "master-key"})
    assert r.status_code == 200 and r.cookies.get("vt_session")
    assert c.get("/api/v1/me").json()["user"]["github"] is False
    # signed in with the key: GitHub gets linked to the owner account (no owner login needed)
    cfg.auth.owner = ""
    gh_login(c, {"id": 77, "login": "realme"})
    me = c.get("/api/v1/me").json()["user"]
    assert me["id"] == 1 and me["login"] == "realme" and me["github"]
    # cookie writes need the CSRF header and our origin
    assert c.post("/auth/logout").status_code == 403
    assert c.patch("/api/v1/me", json={"public": True}, headers={**XH, "Origin": "https://evil.com"}).status_code == 403
    assert c.patch("/api/v1/me", json={"public": True}, headers={**XH, "Origin": BASE}).json()["user"]["public"]
    logins = c.get("/api/v1/account/logins").json()["data"]
    assert len(logins) == 2 and sum(x["current"] for x in logins) == 1
    assert c.post("/auth/logout", headers=XH).status_code == 200
    assert c.get("/api/v1/me").status_code == 401
    cfg.auth.legacy_key = False
    assert c.post("/auth/key", json={"key": "master-key"}).status_code == 401
    assert c.get("/api/v1/ping", headers={"X-API-Key": "master-key"}).status_code == 401


def test_isolation_and_tokens(env):
    cfg, app, client, gh_login = env
    owner = {"X-API-Key": "master-key"}           # legacy key = owner
    c = client()
    assert c.post("/api/v1/events", json=events(), headers=owner).status_code == 200
    a = client()
    gh_login(a, {"id": 2, "login": "alice"})
    assert total(a) == 0 and total(c, headers=owner) > 0
    # alice: enrollment code -> device token -> ingest into her own database
    en = a.post("/api/v1/account/enroll", headers=XH).json()
    assert en["code"].startswith("vte_") and en["code"] in en["unix"]
    dev = c.post("/api/v1/device/enroll", json={"code": en["code"], "machine": "laptop", "os": "linux"}).json()
    assert dev["user"] == "alice" and dev["access_token"].startswith("vtd_")
    assert c.post("/api/v1/device/enroll", json={"code": en["code"]}).status_code == 401   # single use
    dh = {"Authorization": "Bearer " + dev["access_token"]}
    ping = c.get("/api/v1/ping", headers=dh).json()
    assert ping["user"] == "alice" and ping["auth"] == "device"
    assert c.post("/api/v1/events", json=events(minutes=20), headers=dh).status_code == 200
    t_alice, t_owner = total(a), total(c, headers=owner)
    assert t_alice > t_owner > 0
    assert (cfg.data_dir / "users" / "2.db").exists()
    # read-only API key cannot ingest; device token cannot manage the account
    key = a.post("/api/v1/account/tokens", json={"kind": "api", "name": "widget"}, headers=XH).json()
    kh = {"X-API-Key": key["token"]}
    assert total(c, headers=kh) == t_alice
    assert c.post("/api/v1/events", json=events(), headers=kh).status_code == 403
    assert c.get("/api/v1/account/tokens", headers=dh).status_code == 403
    toks = a.get("/api/v1/account/tokens").json()
    assert [d["name"] for d in toks["devices"]] == ["laptop"] and toks["keys"][0]["hint"].startswith("vta_")
    assert "hash" not in toks["keys"][0] and key["token"] not in str(toks)
    # revoke
    assert a.delete(f"/api/v1/account/tokens/{key['id']}", headers=XH).json()["ok"]
    assert c.get("/api/v1/stats", headers=kh).status_code == 401
    # someone else's token id cannot be revoked
    assert c.delete(f"/api/v1/account/tokens/{toks['devices'][0]['id']}", headers=owner).status_code == 404
    # device logout
    assert c.post("/api/v1/device/logout", headers=dh).json()["ok"]
    assert c.get("/api/v1/ping", headers=dh).status_code == 401


def test_device_flow(env):
    cfg, app, client, gh_login = env
    cli = client()
    start = cli.post("/api/v1/device/code", json={"machine": "pc", "os": "windows", "version": "0.3.0"}).json()
    assert start["verification_uri"] == BASE + "/activate" and len(start["user_code"]) == 9
    poll = lambda: cli.post("/api/v1/device/token", json={"device_code": start["device_code"]})
    assert poll().json()["error"] == "authorization_pending"
    assert poll().json()["error"] == "slow_down"
    b = client()
    gh_login(b, {"id": 2, "login": "alice"})
    code = start["user_code"].lower().replace("-", "")
    info = b.get("/api/v1/device/info", params={"code": code}).json()
    assert info["machine"] == "pc" and info["os"] == "windows"
    assert b.post("/api/v1/device/approve", json={"code": code}).status_code == 403   # no CSRF header
    assert b.post("/api/v1/device/approve", json={"code": code}, headers=XH).json()["ok"]
    tok = poll().json()
    assert tok["user"] == "alice" and tok["access_token"].startswith("vtd_")
    assert poll().json()["error"] == "invalid_grant"     # picked up once
    # denied
    s2 = cli.post("/api/v1/device/code", json={}).json()
    b.post("/api/v1/device/approve", json={"code": s2["user_code"], "approve": False}, headers=XH)
    assert cli.post("/api/v1/device/token", json={"device_code": s2["device_code"]}).json()["error"] == "access_denied"


def test_public_profile(env):
    cfg, app, client, gh_login = env
    a = client()
    gh_login(a, {"id": 2, "login": "alice", "name": "Alice"})
    dev = a.post("/api/v1/account/tokens", json={"kind": "api", "scopes": ["read", "ingest"]}, headers=XH).json()
    a.post("/api/v1/events", json=events(project="/srv/secret-project"), headers={"X-API-Key": dev["token"]})
    anon = client()
    assert anon.get("/api/v1/profile/alice").status_code == 404
    assert anon.get("/api/v1/stats", params={"user": "alice"}).status_code == 404
    a.patch("/api/v1/me", json={"public": True}, headers=XH)
    prof = anon.get("/api/v1/profile/alice").json()
    assert prof["name"] == "Alice" and prof["flags"] == []   # a normal session is not marked
    s = anon.get("/api/v1/stats", params={"user": "alice", "range": "today"})
    assert s.status_code == 200 and s.json()["total_seconds"] > 0
    assert s.json()["projects"] == [] and "secret-project" not in s.text
    assert "secret-project" not in anon.get("/api/v1/summaries", params={"user": "alice"}).text
    for path in ("/api/v1/sessions", "/api/v1/status", "/api/v1/durations", "/api/v1/projects"):
        assert anon.get(path, params={"user": "alice"}).status_code == 404, path
    assert anon.get("/api/v1/badge.svg", params={"user": "alice"}).headers["content-type"].startswith("image/svg")
    # her own signed-in view keeps the projects
    assert "secret-project" in a.get("/api/v1/stats", params={"range": "today"}).text


def test_export_and_delete(env):
    cfg, app, client, gh_login = env
    a = client()
    gh_login(a, {"id": 2, "login": "alice"})
    r = a.get("/api/v1/account/export")
    assert r.status_code == 200 and r.content[:15] == b"SQLite format 3"
    assert a.request("DELETE", "/api/v1/account", json={"confirm": "nope"}, headers=XH).status_code == 422
    assert a.request("DELETE", "/api/v1/account", json={"confirm": "alice"}, headers=XH).json()["ok"]
    assert not (cfg.data_dir / "users" / "2.db").exists()
    assert a.get("/api/v1/me").status_code == 401
    o = client()
    o.post("/auth/key", json={"key": "master-key"})
    assert o.request("DELETE", "/api/v1/account", json={"confirm": "boss"}, headers=XH).status_code == 403


def test_failed_auth_rate_limit(env):
    cfg, app, client, gh_login = env
    c = client()
    codes = [c.get("/api/v1/stats", headers={"X-API-Key": f"bad{i}"}).status_code for i in range(32)]
    assert codes[:30] == [401] * 30 and codes[-1] == 429
    # the address is blocked, yet a valid token from it still works: behind a proxy many users share
    # one address, and one client with a revoked token must not lock everybody out
    a = client()
    gh_login(a, {"id": 2, "login": "alice"})
    key = a.post("/api/v1/account/tokens", json={"kind": "api", "name": "w"}, headers=XH).json()["token"]
    assert c.get("/api/v1/stats", headers={"X-API-Key": key}).status_code == 200
    assert c.get("/api/v1/stats", headers={"X-API-Key": "bad"}).status_code == 429
    # ...unlike the legacy key, which may be a weak hand-picked one
    assert c.get("/api/v1/stats", headers={"X-API-Key": "master-key"}).status_code == 429


def pkce():
    v = base64.urlsafe_b64encode(b"v" * 40).rstrip(b"=").decode()
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def test_oauth_mcp(env):
    cfg, app, client, gh_login = env
    c = client()
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]
    prm = c.get("/.well-known/oauth-protected-resource").json()
    assert prm["resource"] == BASE + "/mcp" and prm["authorization_servers"] == [BASE]
    meta = c.get("/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert c.options("/oauth/token").headers["access-control-allow-origin"] == "*"
    # dynamic registration
    assert c.post("/oauth/register", json={"redirect_uris": ["http://evil.com/cb"]}).status_code == 400
    reg = c.post("/oauth/register", json={"redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                                          "client_name": "Claude"}).json()
    cid, redirect = reg["client_id"], reg["redirect_uris"][0]
    verifier, challenge = pkce()
    q = {"response_type": "code", "client_id": cid, "redirect_uri": redirect, "code_challenge": challenge,
         "code_challenge_method": "S256", "state": "st8", "scope": "mcp", "resource": BASE + "/mcp"}
    # not signed in -> login page with next
    r = c.get("/oauth/authorize", params=q, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/login?next=")
    gh_login(c, {"id": 2, "login": "alice"})
    page = c.get("/oauth/authorize", params=q)
    assert page.status_code == 200 and "Claude" in page.text and "claude.ai" in page.text
    csrf = page.text.split('name="csrf" value="')[1].split('"')[0]
    assert c.post("/oauth/authorize", data={**q, "csrf": "bad", "decision": "allow"}).status_code == 403
    r = c.post("/oauth/authorize", data={**q, "csrf": csrf, "decision": "allow"}, follow_redirects=False)
    loc = urlsplit(r.headers["location"])
    back = parse_qs(loc.query)
    assert loc.netloc == "claude.ai" and back["state"] == ["st8"] and back["iss"] == [BASE]
    code = back["code"][0]
    bad = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                       "redirect_uri": redirect, "code_verifier": "x" * 43})
    assert bad.json()["error"] == "invalid_grant"     # wrong verifier burns the code
    # again, properly
    r = c.post("/oauth/authorize", data={**q, "csrf": csrf, "decision": "allow"}, follow_redirects=False)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    tok = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                       "redirect_uri": redirect, "code_verifier": verifier}).json()
    assert tok["token_type"] == "Bearer" and tok["refresh_token"].startswith("vtr_")
    # replaying the code fails and revokes what it produced
    assert c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                        "code_verifier": verifier}).json()["error"] == "invalid_grant"
    r = c.post("/oauth/authorize", data={**q, "csrf": csrf, "decision": "allow"}, follow_redirects=False)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    tok = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                       "code_verifier": verifier}).json()
    anon = TestClient(app, base_url=BASE)
    h = {"Authorization": "Bearer " + tok["access_token"]}
    init = anon.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-ai"}}})
    assert init.status_code == 200
    r = anon.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                           "params": {"name": "vibetime_status"}}).json()
    assert not r["result"].get("isError"), r
    # the chat counts in alice's account, not the owner's
    assert "claude-chat" in r["result"]["content"][0]["text"]
    owner_status = anon.get("/api/v1/status", headers={"X-API-Key": "master-key"}).json()
    assert not owner_status["agents"]
    # refresh rotation: the old refresh token dies, the grant survives
    new = anon.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                          "client_id": cid}).json()
    assert new["refresh_token"] != tok["refresh_token"]
    assert anon.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                           "client_id": cid}).json()["error"] == "invalid_grant"
    h2 = {"Authorization": "Bearer " + new["access_token"]}
    assert anon.post("/mcp", headers=h2, json={"jsonrpc": "2.0", "id": 3, "method": "ping"}).status_code == 200
    apps = c.get("/api/v1/account/tokens").json()["apps"]
    assert len(apps) == 1 and apps[0]["name"] == "Claude"
    # disconnecting the app kills its access tokens
    c.delete(f"/api/v1/account/tokens/{apps[0]['id']}", headers=XH)
    assert anon.post("/mcp", headers=h2, json={"jsonrpc": "2.0", "id": 4, "method": "ping"}).status_code == 401
    # MCP keys from the account page work too
    mk = c.post("/api/v1/account/tokens", json={"kind": "mcp"}, headers=XH).json()
    assert anon.post("/mcp?key=" + mk["token"], json={"jsonrpc": "2.0", "id": 5, "method": "ping"}).status_code == 200
    # a read-only API key is not an MCP credential
    ak = c.post("/api/v1/account/tokens", json={"kind": "api"}, headers=XH).json()
    assert anon.post("/mcp?key=" + ak["token"], json={"jsonrpc": "2.0", "id": 6, "method": "ping"}).status_code == 401
