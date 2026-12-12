"""Server configuration (TOML) with sane defaults."""
from __future__ import annotations

import os
import secrets
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = Path(os.environ.get("VIBETIME_CONFIG", BASE_DIR / "config.toml"))


@dataclass
class AuthConfig:
    github_client_id: str = ""        # GitHub OAuth App (callback: <public_url>/auth/github/callback)
    github_client_secret: str = ""
    owner: str = ""                   # GitHub login of the server owner (gets the original database)
    signup: str = "allowlist"         # open | allowlist | closed: who may create an account via GitHub
    allow: list[str] = field(default_factory=list)   # GitHub logins allowed to sign up (allowlist)
    legacy_key: bool = True           # the server API key still works (= the owner) for old clients

    @property
    def github(self) -> bool:
        return bool(self.github_client_id and self.github_client_secret)


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8777
    workers: int = 1                    # server processes (Python uses one core per process)
    access_log: bool = True             # uvicorn's line per request (nginx keeps its own)
    api_key: str = ""
    public_url: str = ""                # e.g. https://vibe.example.com (used by install scripts)
    public_endpoints: bool = False      # if true, GET stats endpoints need no key
    cors_origins: list[str] = field(default_factory=list)
    database: Path = BASE_DIR / "data" / "vibetime.db"
    dist_dir: Path = BASE_DIR / "dist"  # client binaries served at /download/<os>/<arch>
    timezone: str = "Europe/Moscow"
    timeout_minutes: float = 15.0       # inside an AI turn a pause up to this long counts fully; longer: a break (0)
    ai_gap_minutes: float = 5.0         # the same for tool calls reported without prompts / turn ends (MCP chats)
    generation_tick_seconds: int = 120  # heartbeat density inside long model turns
    max_turn_minutes: float = 30        # longer turns are not filled in (waiting for a permission etc.)
    max_event_age_days: float = 30      # older events are skipped on ingest (the client queue keeps 30 days); 0: off
    ingest_requests_per_minute: int = 300   # per account; over budget: 429 + Retry-After, the client resends later
    ingest_events_per_hour: int = 50_000    # ~100x what heavy real use sends; 0: off
    ingest_events_per_day: int = 200_000
    pterodactyl_names: bool = True      # name /var/lib/pterodactyl/<uuid> projects by server name
    project_aliases: dict[str, str] = field(default_factory=dict)  # root path -> display name
    ignore_projects: list[str] = field(default_factory=list)       # names or root paths
    ignore_agents: list[str] = field(default_factory=list)         # agent ids dropped on ingest
    agent_labels: dict[str, str] = field(default_factory=dict)     # extra/private agent display names
    agents_dir: Path | None = None      # private agents (<id>.toml + <id>.svg); default <data>/agents
    auth_database: Path | None = None   # accounts, tokens, sessions; default <data>/auth.db
    auth: AuthConfig = field(default_factory=AuthConfig)

    @property
    def data_dir(self) -> Path:
        return self.database.parent

    @property
    def auth_db_path(self) -> Path:
        return self.auth_database or self.data_dir / "auth.db"

    @property
    def timeout_ms(self) -> int:
        return int(self.timeout_minutes * 60_000)

    @property
    def ai_gap_ms(self) -> int:
        return int(self.ai_gap_minutes * 60_000)

    @property
    def max_turn_ms(self) -> int:
        return int(self.max_turn_minutes * 60_000)

    @property
    def max_event_age_ms(self) -> int:
        return int(self.max_event_age_days * 86_400_000)


def load_config(path: Path | None = None) -> Config:
    path = Path(path or DEFAULT_CONFIG_PATH)
    cfg = Config()
    raw: dict = {}
    if path.exists():
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    server = raw.get("server", {})
    cfg.host = server.get("host", cfg.host)
    cfg.port = int(server.get("port", cfg.port))
    cfg.workers = max(1, int(server.get("workers", cfg.workers)))
    cfg.access_log = bool(server.get("access_log", cfg.access_log))
    cfg.api_key = os.environ.get("VIBETIME_API_KEY", server.get("api_key", ""))
    cfg.public_url = str(server.get("public_url", cfg.public_url)).rstrip("/")
    cfg.public_endpoints = bool(server.get("public_endpoints", cfg.public_endpoints))
    cfg.cors_origins = list(server.get("cors_origins", cfg.cors_origins))
    storage = raw.get("storage", {})
    if "database" in storage:
        cfg.database = Path(os.path.expanduser(storage["database"]))
    if "auth_database" in storage:
        cfg.auth_database = Path(os.path.expanduser(storage["auth_database"]))
    if "dist_dir" in storage:
        cfg.dist_dir = Path(os.path.expanduser(storage["dist_dir"]))
    tracking = raw.get("tracking", {})
    cfg.timezone = tracking.get("timezone", cfg.timezone)
    cfg.timeout_minutes = float(tracking.get("timeout_minutes", cfg.timeout_minutes))
    cfg.ai_gap_minutes = float(tracking.get("ai_gap_minutes", cfg.ai_gap_minutes))
    cfg.generation_tick_seconds = int(tracking.get("generation_tick_seconds", cfg.generation_tick_seconds))
    cfg.max_turn_minutes = float(tracking.get("max_turn_minutes", cfg.max_turn_minutes))
    cfg.max_event_age_days = float(tracking.get("max_event_age_days", cfg.max_event_age_days))
    limits = raw.get("limits", {})
    cfg.ingest_requests_per_minute = int(limits.get("requests_per_minute", cfg.ingest_requests_per_minute))
    cfg.ingest_events_per_hour = int(limits.get("events_per_hour", cfg.ingest_events_per_hour))
    cfg.ingest_events_per_day = int(limits.get("events_per_day", cfg.ingest_events_per_day))
    cfg.ignore_agents = list(tracking.get("ignore_agents", cfg.ignore_agents))
    cfg.agent_labels = {str(k): str(v) for k, v in raw.get("agents", {}).get("labels", {}).items()}
    projects = raw.get("projects", {})
    cfg.project_aliases = dict(projects.get("aliases", {}))
    cfg.ignore_projects = list(projects.get("ignore", []))
    cfg.pterodactyl_names = bool(projects.get("pterodactyl_names", cfg.pterodactyl_names))
    auth = raw.get("auth", {})
    cfg.auth = AuthConfig(
        github_client_id=str(auth.get("github_client_id", "")),
        github_client_secret=os.environ.get("VIBETIME_GITHUB_CLIENT_SECRET",
                                            str(auth.get("github_client_secret", ""))),
        owner=str(auth.get("owner", "")),
        signup=str(auth.get("signup", "allowlist")).lower(),
        allow=[str(x) for x in auth.get("allow", [])],
        legacy_key=bool(auth.get("legacy_key", True)))
    if not cfg.api_key and cfg.auth.legacy_key:  # no server key at all once accounts are the only way in
        cfg.api_key = _persisted_api_key(cfg.database.parent)
    agents = raw.get("agents", {})
    cfg.agents_dir = Path(os.path.expanduser(agents["dir"])) if "dir" in agents else cfg.database.parent / "agents"
    from .agents import AGENT_LABELS, load_custom_agents
    AGENT_LABELS.update(cfg.agent_labels)
    load_custom_agents(cfg.agents_dir)
    return cfg


def _persisted_api_key(data_dir: Path) -> str:
    data_dir.mkdir(parents=True, exist_ok=True)
    key_file = data_dir / "api_key"
    if not key_file.exists():
        try:   # "x": several worker processes may start at once, the first one writes the key
            with open(key_file, "x") as fh:
                key_file.chmod(0o600)
                fh.write("vt_" + secrets.token_urlsafe(32) + "\n")
        except FileExistsError:
            pass
    for _ in range(50):
        key = key_file.read_text().strip()
        if key:
            return key
        time.sleep(0.02)   # another process created the file and is writing it
    raise RuntimeError(f"empty {key_file}")
