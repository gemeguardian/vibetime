"""Server command line: vibetime-server serve | key | install-command | users | disable | enable | today | stats.

The per-machine tracker is the separate `vibetime` client (Go, see client/).
"""
from __future__ import annotations

import argparse
import json
import logging
import socket
import sys

from .config import load_config
from .db import Database
from .installers import install_commands
from .stats import StatsEngine
from .timeutil import get_tz, resolve_range


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="vibetime-server", description="vibetime server (WakaTime for vibecoders)")
    p.add_argument("--config", help="path to config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve", help="run the HTTP API")
    sub.add_parser("key", help="print the API key")
    ic = sub.add_parser("install-command", help="print the one-line client install commands")
    ic.add_argument("--url", help="public server URL (default: server.public_url or http://host:port)")
    ic.add_argument("--user", help="account login (default: the owner)")
    ic.add_argument("--legacy", action="store_true", help="use the server key instead of a one-time install code")
    sub.add_parser("users", help="list accounts")
    for name in ("disable", "enable"):
        d = sub.add_parser(name, help=f"{name} an account (disabling signs it out everywhere)")
        d.add_argument("login")

    fl = sub.add_parser("flags", help="days that look farmed (anti-abuse marks, the stats are not changed)")
    fl.add_argument("--days", type=int, default=30, help="how far back (default: 30)")
    fl.add_argument("--user", help="one account (default: all)")
    fl.add_argument("--json", action="store_true")

    for name in ("today", "stats"):
        t = sub.add_parser(name, help="print stats")
        t.add_argument("--range", default="today")
        t.add_argument("--start")
        t.add_argument("--end")
        t.add_argument("--lang", default="ru", choices=["ru", "en"])
        t.add_argument("--machine")
        t.add_argument("--agent")
        t.add_argument("--project")
        t.add_argument("--json", action="store_true")

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(a.config)

    if a.cmd == "key":
        if not cfg.api_key:
            print("the server key is off ([auth] legacy_key = false): use tokens from the account page", file=sys.stderr)
            return 1
        print(cfg.api_key)
        return 0
    if a.cmd == "install-command":
        url = (a.url or cfg.public_url or f"http://{_host(cfg.host)}:{cfg.port}").rstrip("/")
        key = cfg.api_key
        if a.legacy and not key:
            print("the server key is off ([auth] legacy_key = false)", file=sys.stderr)
            return 1
        if not a.legacy:
            from .accounts import ENROLL_TTL, Accounts
            acc = Accounts(cfg.auth_db_path, cfg.auth.owner or "owner")
            user = acc.by_login(a.user) if a.user else acc.owner()
            if not user:
                print(f"no such user: {a.user}", file=sys.stderr)
                return 1
            key, _ = acc.issue(user["id"], "enroll", name="install", scopes=set(), ttl_ms=ENROLL_TTL)
            print(f"# one-time install code for {user['login']}, valid for 1 hour\n")
        commands = install_commands(url, key)
        print("# Linux / macOS", commands["unix"], "\n# Windows (PowerShell)", commands["windows"], sep="\n")
        return 0
    if a.cmd in ("users", "disable", "enable"):
        import time
        from .accounts import Accounts
        acc = Accounts(cfg.auth_db_path, cfg.auth.owner or "owner")
        if a.cmd == "users":
            for u in acc.users():
                seen = time.strftime("%Y-%m-%d %H:%M", time.localtime(u["last_login_at"] / 1000)) \
                    if u["last_login_at"] else "-"
                flags = ",".join(f for f, on in (("owner", u["id"] == 1), ("github", u["github_id"]),
                                                 ("public", u["public"]), ("DISABLED", u["disabled"])) if on)
                print(f"{u['id']:>4}  {u['login']:<24} {seen:<17} {flags}")
            return 0
        user = acc.by_login(a.login)
        if not user:
            print(f"no such user: {a.login}", file=sys.stderr)
            return 1
        acc.update_user(user["id"], disabled=1 if a.cmd == "disable" else 0)
        if a.cmd == "disable":
            acc.end_other_sessions(user["id"], None)
        print(f"{user['login']}: {a.cmd}d")
        return 0
    if a.cmd == "flags":
        return _flags(cfg, a)
    if a.cmd == "serve":
        import os
        from pathlib import Path
        import uvicorn
        opts = dict(host=cfg.host, port=cfg.port, log_level="info", access_log=cfg.access_log,
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1",
                    timeout_keep_alive=65)   # longer than nginx keeps idle upstream connections (60 s)
        if cfg.workers > 1:   # Python runs one thread at a time per process: one process per core
            if a.config:      # the workers load the config themselves
                os.environ["VIBETIME_CONFIG"] = str(Path(a.config).resolve())
            uvicorn.run("vibetime.api.app:serve_app", factory=True, workers=cfg.workers, **opts)
        else:
            from .api.app import serve_app
            uvicorn.run(serve_app(cfg), **opts)
        return 0

    db = Database(cfg.database)
    tz = get_tz(cfg.timezone)
    eng = StatsEngine(cfg, db)
    tr = resolve_range(a.range if a.cmd == "stats" else "today", tz, a.start, a.end,
                       first_activity=lambda: eng.first_activity(tz))
    res = eng.summary(tr, lang=a.lang, limit=10, machine=a.machine, agent=a.agent, project=a.project)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(res["human_readable"])
    titles = (("languages", "Languages", "Языки"), ("projects", "Projects", "Проекты"),
              ("agents", "Agents", "Агенты"), ("models", "Models", "Модели"), ("machines", "Machines", "Машины"))
    for dim, en, ru in titles:
        if res[dim]:
            print(f"\n{ru if a.lang == 'ru' else en}:")
            for it in res[dim][:8]:
                name = it.get("label") or it["name"]
                print(f"  {name:<28} {it['text']:<22} {it['percent']:5.1f}%")
    return 0


REASON_TEXT = {
    "marathon": "16+ h of AI time a day, several days in a row",
    "robotic": "events at even intervals, like a script",
    "sparse": "hours of AI time from next to no events",
    "empty": "hours of work without a tool call, token or edit",
}


def _flags(cfg, a) -> int:
    from datetime import timedelta
    from .abuse import flag_days
    from .accounts import Accounts
    from .tenants import Tenants
    from .timeutil import today
    acc = Accounts(cfg.auth_db_path, cfg.auth.owner or "owner")
    users = [acc.by_login(a.user)] if a.user else list(acc.users())
    if a.user and not users[0]:
        print(f"no such user: {a.user}", file=sys.stderr)
        return 1
    tenants, out = Tenants(cfg), {}
    for u in users:
        t = tenants.get(u)
        tz = get_tz(t.cfg.timezone)
        end = today(tz)
        flags = flag_days(t.engine, tz, end - timedelta(days=max(1, a.days) - 1), end)
        if flags:
            out[u["login"]] = {d.isoformat(): fs for d, fs in flags.items()}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if not out:
        print(f"no flagged days in the last {a.days} days ({len(users)} account(s) checked)")
        return 0
    for login, days in out.items():
        print(f"{login}: {len(days)} flagged day(s)")
        for d, fs in days.items():
            for f in fs:
                extra = ", ".join(f"{k}={v}" for k, v in f.items() if k != "reason")
                print(f"  {d}  {f['reason']:<9} {REASON_TEXT[f['reason']]}  ({extra})")
    return 0


def _host(h: str) -> str:
    if h in ("0.0.0.0", "::", ""):
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    return h


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
