"""vibetime hooks for gptme (installed by `vibetime setup`).

Reports prompts, tool calls and turn ends to the local `vibetime` client, which
enriches and queues them for your vibetime server. Never raises into gptme.
"""

import json
import subprocess
import time
from pathlib import Path

BIN = "__VIBETIME_BIN__"
AGENT = "__VIBETIME_AGENT__"

_turn_start = {}
_titled = set()


def _send(ev):
    try:
        subprocess.run(
            [BIN, "ingest", "--agent", AGENT],
            input=(json.dumps(ev) + "\n").encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def _model():
    try:
        from gptme.llm.models import get_default_model

        m = get_default_model()
        return m.full if m else None
    except Exception:
        return None


def _current():
    try:
        from gptme.logmanager import LogManager

        return LogManager.get_current_log()
    except Exception:
        return None


def _ids(manager=None, workspace=None, logdir=None):
    manager = manager or _current()
    logdir = logdir or getattr(manager, "logdir", None)
    workspace = workspace or getattr(manager, "workspace", None)
    session = Path(logdir).name if logdir else ""
    return session, str(workspace) if workspace else None, manager


def _push(ev, manager=None, workspace=None, logdir=None):
    session, cwd, _ = _ids(manager, workspace, logdir)
    if not session:
        return
    ev.update(session=session, agent=AGENT, integration="plugin", ts=int(time.time() * 1000))
    if cwd:
        ev["cwd"] = cwd
    model = _model()
    if model and "model" not in ev:
        ev["model"] = model
    _send(ev)


def _last_user_text(manager):
    try:
        for m in reversed(manager.log.messages):
            if m.role == "user":
                return m.content or ""
    except Exception:
        pass
    return ""


def on_session_start(logdir=None, workspace=None, initial_msgs=None, **kw):
    try:
        _push({"type": "session_start"}, workspace=workspace, logdir=logdir)
    except Exception:
        pass
    return
    yield


def on_session_end(manager=None, **kw):
    try:
        _push({"type": "session_end"}, manager=manager, logdir=kw.get("logdir"))
    except Exception:
        pass
    return
    yield


def on_turn_pre(manager=None, **kw):
    try:
        session, _, manager = _ids(manager)
        _turn_start[session] = time.time()
        ev = {"type": "prompt"}
        text = _last_user_text(manager)
        if session not in _titled and text.strip():
            _titled.add(session)
            ev["title"] = " ".join(text.split())[:80]
        _push(ev, manager=manager)
    except Exception:
        pass
    return
    yield


def on_tool_post(data=None, **kw):
    try:
        tu = getattr(data, "tool_use", None)
        if tu is not None:
            args = getattr(tu, "kwargs", None) or {}
            if not args and getattr(tu, "args", None):
                args = {"args": list(tu.args)}
            _push({"type": "tool", "tool": tu.tool, "tool_input": args}, workspace=getattr(data, "workspace", None))
    except Exception:
        pass
    return
    yield


def on_turn_post(manager=None, **kw):
    try:
        session, _, manager = _ids(manager)
        ev = {"type": "turn_end"}
        t0 = _turn_start.pop(session, None)
        if t0:
            ev["duration_ms"] = int((time.time() - t0) * 1000)
        _push(ev, manager=manager)
    except Exception:
        pass
    return
    yield


def register():
    from gptme.hooks import HookType, register_hook

    register_hook("vibetime.session_start", HookType.SESSION_START, on_session_start)
    register_hook("vibetime.session_end", HookType.SESSION_END, on_session_end)
    register_hook("vibetime.turn_pre", HookType.TURN_PRE, on_turn_pre)
    register_hook("vibetime.tool_post", HookType.TOOL_EXECUTE_POST, on_tool_post)
    register_hook("vibetime.turn_post", HookType.TURN_POST, on_turn_post)
