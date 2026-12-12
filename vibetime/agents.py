"""Known AI coding tools (display names) and model-name normalization."""
from __future__ import annotations

import logging
import re
import tomllib
from pathlib import Path

log = logging.getLogger("vibetime")

AGENT_LABELS = {
    "claude-code": "Claude Code",
    "codex": "Codex CLI",
    "cursor": "Cursor",
    "gemini-cli": "Gemini CLI",
    "qwen-code": "Qwen Code",
    "antigravity": "Antigravity",
    "opencode": "OpenCode",
    "gitlab-duo": "GitLab Duo CLI",
    "copilot": "GitHub Copilot CLI",
    "windsurf": "Windsurf (Devin Desktop)",
    "kiro": "Kiro IDE",
    "kiro-cli": "Kiro CLI",
    "vscode": "VS Code",
    "cline": "Cline",
    "cline-cli": "Cline CLI",
    "kilo": "Kilo Code",
    "roo-code": "Roo Code",
    "junie": "JetBrains Junie",
    "zed": "Zed",
    "amp": "Amp",
    "augment": "Augment",
    "goose": "Goose",
    "factory-droid": "Factory Droid",
    "qoder": "Qoder",
    "codebuddy": "CodeBuddy",
    "letta": "Letta Code",
    "grok-cli": "Grok CLI",
    "crush": "Crush",
    "mistral-vibe": "Mistral Vibe",
    "pi": "Pi",
    "trae": "Trae",
    "kimi-cli": "Kimi Code",
    "trae-cn": "Trae CN",
    "devin": "Devin for Terminal",
    "iflow": "iFlow CLI",
    "cortex-code": "Cortex Code",
    "tabnine": "Tabnine CLI",
    "firebender": "Firebender",
    "aider": "Aider",
    "continue": "Continue",
    "claude-desktop": "Claude Desktop",
    "claude-desktop-code": "Claude Desktop (Code)",
    "visual-studio": "Visual Studio",
    "mastra-code": "Mastra Code",
    "amazon-q": "Amazon Q Developer",
    "grok-build": "Grok Build",
    "hermes": "Hermes Agent",
    "zcode": "ZCode",
    "command-code": "Command Code",
    "deepagents": "Deep Agents Code",
    "openhands": "OpenHands CLI",
    "neovate": "Neovate Code",
    "kode": "Kode",
    "blackbox": "Blackbox CLI",
    "pochi": "Pochi",
    "forge": "ForgeCode",
    "rovodev": "Rovo Dev CLI",
    "bob": "IBM Bob",
    "aiderdesk": "AiderDesk",
    "autohand": "Autohand Code",
    "deepseek-harness": "DeepSeek Harness",
    "oh-my-pi": "oh-my-pi",
    "open-interpreter": "Open Interpreter",
    "reasonix": "DeepSeek Reasonix",
    "deepcode": "DeepCode",
    "openharness": "OpenHarness",
    "jcode": "jcode",
    "claw-code": "Claw Code",
    "codewhale": "Codewhale",
    "claurst": "Claurst",
    "qoder-cn": "Qoder CN",
    "mimo-code": "MiMo Code",
    "every-code": "Every Code",
    "xum": "Xum (Mux)",
    "pool": "Poolside (pool)",
    "muse-code": "Muse Code (Meta)",
    "warp": "Warp",
    "warp-cli": "Warp Agent CLI",
    "zoo-code": "Zoo Code",
    "codebuff": "Codebuff / Freebuff",
    "openclaw": "OpenClaw",
    "gptme": "gptme",
    "jetbrains-ai": "JetBrains AI Assistant",
    "refact": "Refact.ai",
    "copilot-jetbrains": "GitHub Copilot (JetBrains)",
    "copilot-xcode": "GitHub Copilot (Xcode)",
    "claude-chat": "Claude (чат)",
    "chatgpt": "ChatGPT",
    "android-studio": "Android Studio Gemini",
    "perplexity": "Perplexity",
    "le-chat": "Le Chat",
    "remote-mcp": "Удалённый MCP",
    "custom": "Custom",
}


# Private agents loaded from the agents folder (see load_custom_agents): id -> {id, name, icon}
CUSTOM_AGENTS: dict[str, dict] = {}
# their remote MCP client names (``mcp_client`` regex in the toml): [(pattern, id)]
CUSTOM_CLIENTS: list[tuple[re.Pattern, str]] = []

_SVG_BAD = re.compile(r"<script[\s\S]*?</script>|<foreignObject[\s\S]*?</foreignObject>"
                      r"|\son\w+\s*=\s*(\"[^\"]*\"|'[^']*')|javascript:", re.I)


def _svg(text: str) -> dict | None:
    """SVG file -> {viewBox, body} with scripts/handlers stripped."""
    m = re.search(r"<svg\b([^>]*)>([\s\S]*)</svg>", text, re.I)
    if not m:
        return None
    vb = re.search(r'viewBox="([^"]+)"', m.group(1))
    body = re.sub(r"<title>[\s\S]*?</title>|<!--[\s\S]*?-->", "", m.group(2))
    return {"viewBox": vb.group(1) if vb else "0 0 24 24", "body": _SVG_BAD.sub("", body).strip()}


def load_custom_agents(folder: Path | None) -> dict[str, dict]:
    """Reads private agent definitions from ``folder`` (kept out of the repo).

    Each agent is ``<id>.toml`` with ``name = "..."`` and optionally ``icon = "file.svg"``
    (relative to the folder); without it ``<id>.svg`` next to the toml is used, if present.
    ``mcp_client = "regex"`` attributes remote MCP clients whose name matches to the agent.
    """
    CUSTOM_AGENTS.clear()
    CUSTOM_CLIENTS.clear()
    if not folder or not folder.is_dir():
        return CUSTOM_AGENTS
    for f in sorted(folder.glob("*.toml")):
        try:
            raw = tomllib.loads(f.read_text(encoding="utf-8"))
        except Exception as e:  # a broken file must not take the server down
            log.warning("agents: %s: %s", f.name, e)
            continue
        aid = str(raw.get("id") or f.stem).strip()
        if not aid:
            continue
        icon = None
        icon_file = folder / str(raw.get("icon") or f"{f.stem}.svg")
        if icon_file.is_file():
            icon = _svg(icon_file.read_text(encoding="utf-8", errors="replace"))
        CUSTOM_AGENTS[aid] = {"id": aid, "name": str(raw.get("name") or aid), "icon": icon}
        AGENT_LABELS[aid] = CUSTOM_AGENTS[aid]["name"]
        if raw.get("mcp_client"):
            try:
                CUSTOM_CLIENTS.append((re.compile(str(raw["mcp_client"]), re.I), aid))
            except re.error as e:
                log.warning("agents: %s: mcp_client: %s", f.name, e)
    return CUSTOM_AGENTS


def agent_label(agent: str | None) -> str:
    return AGENT_LABELS.get(agent or "", agent or "unknown")


_MODEL_PREFIXES = ("makey-", "zen-", "models/")
_MODEL_ALIASES = {
    # GitLab Duo Agentic Chat doesn't say which model it used -> Unknown
    "__default__duo_agent_platform_agentic_chat": None,
    "__default__duo_agent_platform": "gitlab-duo-agent",
}


def normalize_model(model: str | None) -> str | None:
    """'antigravity/gemini-3.8-flash-high' -> 'gemini-3.8-flash-high' (drop router prefixes)."""
    if not model or not isinstance(model, str):
        return None
    m = model.strip()
    if m.lower() in ("auto", "default", "unknown", "<synthetic>"):
        return None
    if m in _MODEL_ALIASES:
        return _MODEL_ALIASES[m]
    if "/" in m:
        m = m.rsplit("/", 1)[-1]
    for p in _MODEL_PREFIXES:
        if m.lower().startswith(p):
            m = m[len(p):]
    return m[:128] or None
