"""Per-user storage: every account has its own SQLite database, stats engine and ingestor."""
from __future__ import annotations

import dataclasses
import queue
import sqlite3
import threading
from collections import OrderedDict
from dataclasses import dataclass

from .config import Config
from .db import Database
from .events import EventIngestor
from .stats import StatsEngine

MAX_OPEN = 64


@dataclass
class Tenant:
    uid: int
    cfg: Config
    db: Database
    engine: StatsEngine
    ingestor: EventIngestor


class Tenants:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.open: OrderedDict[int, Tenant] = OrderedDict()
        self.pinned: dict[int, Tenant] = {}
        self._closing: queue.SimpleQueue[list[sqlite3.Connection]] = queue.SimpleQueue()
        self._closer: threading.Thread | None = None

    def user_cfg(self, user: dict) -> Config:
        tz = user.get("timezone") or self.cfg.timezone
        if not user.get("db"):   # the owner: the original database and all server-side tweaks
            return dataclasses.replace(self.cfg, timezone=tz)
        return dataclasses.replace(self.cfg, database=self.cfg.data_dir / user["db"], timezone=tz,
                                   project_aliases={}, ignore_projects=[], ignore_agents=[],
                                   pterodactyl_names=False)

    def _build(self, user: dict) -> Tenant:
        cfg = self.user_cfg(user)
        db = Database(cfg.database)
        engine = StatsEngine(cfg, db)
        return Tenant(user["id"], cfg, db, engine, EventIngestor(cfg, db, on_change=engine.invalidate))

    def get(self, user: dict) -> Tenant:
        uid = user["id"]
        with self.lock:
            t = self.pinned.get(uid) or self.open.get(uid)
            if t:
                if uid in self.open:
                    self.open.move_to_end(uid)
                if t.cfg.timezone != (user.get("timezone") or self.cfg.timezone):
                    t.cfg = t.engine.cfg = t.ingestor.cfg = self.user_cfg(user)
                    t.engine.invalidate()
                return t
            t = self._build(user)
            if not user.get("db"):
                self.pinned[uid] = t
            else:
                self.open[uid] = t
                while len(self.open) > MAX_OPEN:   # least recently used: free its connections
                    self._retire(self.open.popitem(last=False)[1])
            return t

    def _retire(self, t: Tenant) -> None:
        """Closing the last connection of a database checkpoints its WAL (an fsync): too slow for
        the request path, so a background thread does it. Called with self.lock held."""
        self._closing.put(t.db.detach())
        if self._closer is None:
            self._closer = threading.Thread(target=self._close_loop, name="vt-db-closer", daemon=True)
            self._closer.start()

    def _close_loop(self) -> None:
        while True:
            for conn in self._closing.get():
                try:
                    conn.close()
                except Exception:   # one bad connection must not stop the closer
                    pass

    def forget(self, uid: int) -> None:
        with self.lock:
            gone = (self.open.pop(uid, None), self.pinned.pop(uid, None))
        for t in gone:
            if t:
                t.db.close()
