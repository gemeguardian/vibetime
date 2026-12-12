"""Project detection from absolute paths.

A "project" is the git repo (or the first-level directory) under a *container*
directory such as ``/root``, ``/opt``, ``/home/<user>`` or ``/var/lib/pterodactyl``.
Works even when the files no longer exist (falls back to path structure).
"""
from __future__ import annotations

import os
import re
from functools import lru_cache

MARKERS = (".git", "go.mod", "Cargo.toml", "package.json", "pyproject.toml", "setup.py",
           "CMakeLists.txt", "build.gradle", "build.gradle.kts", "settings.gradle",
           "settings.gradle.kts", "composer.json", "Gemfile", "pubspec.yaml", "Makefile")

# Directories that hold projects but are never projects themselves.
STATIC_CONTAINERS = {
    "/", "/root", "/home", "/opt", "/srv", "/tmp", "/mnt", "/media", "/data", "/var/www",
    "/var/lib/pterodactyl", "/var/lib/pterodactyl/volumes", "/usr/local/src", "/workspace",
    "/root/.config", "/root/.local", "/root/.local/share", "/root/go/src", "/root/projects",
    "/root/src", "/root/code", "/root/dev", "/root/Downloads",
}
# Paths that are system areas: activity there is attributed to the virtual "server" project.
SYSTEM_PREFIXES = ("/etc/", "/usr/", "/var/", "/lib/", "/lib64/", "/bin/", "/sbin/", "/proc/",
                   "/sys/", "/boot/", "/run/", "/dev/")
# ...except these, which hold real projects
PROJECT_AREAS = ("/var/www/", "/var/lib/pterodactyl/", "/usr/local/src/")
SERVER_PROJECT = "server"
# Generic grouping folders: when they have no marker of their own, the project is one level deeper.
GROUPING_NAMES = {"plugins", "projects", "repos", "apps", "services", "sites", "code", "src",
                  "work", "volumes", "bots", "modules", "sources", "packages", "experiments"}

_ABS_PATH_RE = re.compile(r"(?<![\w.~:/-])(/(?:[\w.@+-]+/)*[\w.@+-]+)")


def _is_container(path: str) -> bool:
    if path in STATIC_CONTAINERS:
        return True
    parts = path.strip("/").split("/")
    # /home/<user>, /home/<user>/.config, /home/<user>/.local/share
    if parts[0] == "home" and len(parts) == 2:
        return True
    if parts[0] == "home" and len(parts) >= 3 and parts[2] in (".config", ".local"):
        return len(parts) <= 4
    return False


@lru_cache(maxsize=65536)
def _has_marker(directory: str, marker: str) -> bool:
    try:
        return os.path.exists(os.path.join(directory, marker))
    except OSError:
        return False


@lru_cache(maxsize=65536)
def project_root_for_path(path: str | None, is_dir: bool = False) -> str | None:
    """Return the absolute project root for an absolute file/dir path (or None)."""
    if not path or not path.startswith("/"):
        return None
    path = os.path.normpath(path)
    prefix = path + "/"
    if prefix.startswith(SYSTEM_PREFIXES) and not prefix.startswith(PROJECT_AREAS):
        return SERVER_PROJECT
    directory = path if is_dir else os.path.dirname(path)
    chain: list[str] = []
    cur = directory
    while True:
        if _is_container(cur):
            break
        chain.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    if not chain:
        return None  # file directly inside a container (e.g. /root/notes.md)
    chain.reverse()  # top-most first
    for d in chain:  # outermost git repository wins (monorepos)
        if _has_marker(d, ".git"):
            return d
    for d in chain:  # then outermost dir with any project marker
        if any(_has_marker(d, m) for m in MARKERS[1:]):
            return d
    if len(chain) > 1 and os.path.basename(chain[0]).lower() in GROUPING_NAMES:
        return chain[1]
    return chain[0]


def project_name(root: str | None) -> str | None:
    if root is None:
        return None
    if root == SERVER_PROJECT:
        return SERVER_PROJECT
    return os.path.basename(root.rstrip("/")) or root


def paths_in_command(cmd: str | None, limit: int = 8) -> list[str]:
    """Absolute paths mentioned in a shell command (best effort)."""
    if not cmd:
        return []
    out: list[str] = []
    for m in _ABS_PATH_RE.finditer(cmd[:4000]):
        p = m.group(1)
        if p.startswith(("/dev/", "/proc/")) or len(p) < 3:
            continue
        out.append(p)
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- pterodactyl
_PTERO_CACHE: dict = {"at": 0.0, "names": {}}
_UUID_RE = re.compile(r"^/var/lib/pterodactyl/(?:volumes/)?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


def pterodactyl_server_name(root: str) -> str | None:
    """Resolve /var/lib/pterodactyl/<uuid> to the server name from the panel DB (cached 10 min)."""
    m = _UUID_RE.match(root or "")
    if not m:
        return None
    import subprocess
    import time as _time
    if _time.time() - _PTERO_CACHE["at"] > 600:
        names: dict[str, str] = {}
        try:
            out = subprocess.run(["mysql", "-N", "-B", "-e", "SELECT uuid, name FROM panel.servers"],
                                 capture_output=True, text=True, timeout=5)
            for line in out.stdout.splitlines():
                uuid, _, name = line.partition("\t")
                if uuid and name:
                    names[uuid.strip()] = name.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        _PTERO_CACHE.update(at=_time.time(), names=names)
    return _PTERO_CACHE["names"].get(m.group(1))
