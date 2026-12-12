"""Grouping of model variants into one family for the dashboard.

'gemini-3.8-flash-high' and 'gemini-3.8-flash' -> 'gemini-3.8-flash' (Gemini 3.8 Flash);
'DeepSeek-V4.1-Flash', 'deepseek-v4.1-flash-free', 'DeepSeek-V4.1-Flash-1017', 'deepseek-v4.1-flash-uncensored'
-> 'deepseek-v4.1-flash' (DeepSeek V4.1 Flash).

Only decorations are removed from the end of a name: reasoning effort, free/fast tiers, date or build stamps,
context size and hosting provider. The version and the model line are never touched, so 'deepseek-v4-flash'
and 'deepseek-v4.1-flash', or 'gpt-5.6-sol' and 'gpt-5.6-terra', stay apart. Names the module doesn't know
(custom or local models) are grouped by the same rules and keep their own spelling.
"""
from __future__ import annotations

import re
from collections.abc import Container
from functools import lru_cache

# suffixes that describe how a model was called, not which model it is
_DECOR = {
    "high", "low", "medium", "minimal", "xhigh", "none",          # reasoning effort
    "thinking", "reasoning", "nothink", "no-think",               # thinking toggles
    "free", "fast", "turbo-free", "uncensored", "abliterated",    # tiers / fine-tunes of the same base
    "latest", "preview", "exp", "experimental", "beta",
    "vertex", "bedrock", "azure", "fireworks", "together", "groq", "openrouter", "cerebras", "deepinfra",
}
_STAMP = re.compile(r"^(\d{4}|\d{6}|\d{8})$")                      # 1017, 250514, 20250514
_DATE_TAIL = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{2}-\d{2})$")       # -2025-05-14, -05-14
_CTX = re.compile(r"(\[[^\]]*\]|-\d+[km])$", re.I)                  # [1m], -128k

_BRANDS = {
    "gpt": "GPT", "glm": "GLM", "o1": "o1", "o3": "o3", "o4": "o4",
    "gemini": "Gemini", "gemma": "Gemma", "claude": "Claude", "deepseek": "DeepSeek", "qwen": "Qwen",
    "grok": "Grok", "kimi": "Kimi", "mimo": "MiMo", "minimax": "MiniMax", "llama": "Llama",
    "mistral": "Mistral", "codestral": "Codestral", "devstral": "Devstral", "nemotron": "Nemotron",
    "ling": "Ling", "phi": "Phi", "command": "Command", "hy3": "Hy3",
}
_BRAND_PREFIXES = sorted(_BRANDS, key=len, reverse=True)
_LABELS = {"gitlab-duo": "GitLab Duo", "gitlab-duo-agent": "GitLab Duo Agent"}
_HYPHEN_BRANDS = {"gpt", "glm"}    # GPT-5.6, GLM-5.3
_WORDS = {"oss": "OSS", "vl": "VL", "r1": "R1", "mini": "mini", "nano": "nano"}


def _base(name: str) -> str:
    """Name without decorations, original letter case kept."""
    m = name.strip().replace("_", "-").replace(" ", "-")
    m = re.sub(r"-+", "-", m).strip("-")
    while True:
        prev = m
        m = _CTX.sub("", m)
        d = _DATE_TAIL.search(m)
        if d and re.search(r"[a-zA-Z]", m[:d.start()]):
            m = m[:d.start()]
        if "-" in m:
            head, tail = m.rsplit("-", 1)
            if (tail.lower() in _DECOR or _STAMP.match(tail)) and re.search(r"[a-zA-Z]", head):
                m = head
        if m == prev:
            break
    # claude-opus-4-6 -> claude-opus-4.6 (single digits only, dates are longer)
    m = re.sub(r"(?<=[a-zA-Z])-(\d)-(\d)$", r"-\1.\2", m)
    return m or name.strip()


def _pretty_token(tok: str) -> str:
    if tok in _WORDS:
        return _WORDS[tok]
    if re.fullmatch(r"[\d.]+[bmk]|a\d+b", tok):     # 405b -> 405B, a3b -> A3B
        return tok.upper()
    if re.fullmatch(r"[a-z]\d[\w.]*", tok):          # v4.1 -> V4.1, k3 -> K3
        return tok[0].upper() + tok[1:]
    if re.fullmatch(r"[\d.]+[a-z]?", tok):
        return tok
    return tok[:1].upper() + tok[1:]


@lru_cache(maxsize=4096)
def model_family(name: str | None) -> tuple[str, str] | None:
    """Raw model name -> (family key, display label); None for unknown."""
    if not name:
        return None
    base = _base(name)
    key = base.lower()
    if key in _LABELS:
        return key, _LABELS[key]
    toks = key.split("-")
    head = toks[0]
    brand = next((b for b in _BRAND_PREFIXES if head.startswith(b)), None)
    if brand is None:
        return key, base     # custom / unknown model: keep its own spelling
    if brand in ("o1", "o3", "o4"):
        return key, key      # o4-mini
    rest = head[len(brand):]
    label = _BRANDS[brand]
    if rest:
        label += rest        # qwen3.8 -> Qwen3.8
        tail = toks[1:]
    elif brand in _HYPHEN_BRANDS and len(toks) > 1 and re.match(r"\d", toks[1]):
        label += "-" + toks[1]
        tail = toks[2:]
    else:
        tail = toks[1:]
    words = [_pretty_token(t) for t in tail]
    return key, " ".join([label, *words])


def group_models(acc: dict, total_ms: int, duration, lang: str, limit: int | None = None) -> list[dict]:
    """{raw model: ms} -> families sorted by time, each with its variants."""
    fams: dict[str, dict] = {}
    for raw, ms in acc.items():
        if not ms:
            continue
        f = model_family(raw)
        key, label = f if f else ("Unknown", "Unknown")
        g = fams.setdefault(key, {"ms": 0, "label": label, "variants": {}})
        g["ms"] += ms
        g["variants"][raw or "Unknown"] = g["variants"].get(raw or "Unknown", 0) + ms
    items = sorted(fams.items(), key=lambda kv: -kv[1]["ms"])
    if limit:
        items = items[:limit]
    pct = lambda ms: round(ms * 100 / total_ms, 2) if total_ms else 0.0
    return [{
        "name": key, "label": g["label"], "percent": pct(g["ms"]), **duration(g["ms"] / 1000, lang),
        "variants": [{"name": v, "percent": pct(ms), **duration(ms / 1000, lang)}
                     for v, ms in sorted(g["variants"].items(), key=lambda kv: -kv[1])],
    } for key, g in items]


def matches(raw: str | None, wanted: Container[str]) -> bool:
    """Model filter: exact raw name or the family key."""
    r = (raw or "").lower()
    if r in wanted:
        return True
    f = model_family(raw)
    return bool(f) and f[0] in wanted
