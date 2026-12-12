// vibetime plugin for Neovate Code (~/.neovate/plugins/vibetime.js).
// Installed by `vibetime setup`; reports prompts, tool calls, tokens and turn time to
// the local `vibetime` client, which enriches and queues them for your vibetime server.
// CommonJS on purpose: Neovate loads plugins through jiti, and its npm build cannot
// transpile ESM (missing babel.cjs), so ESM plugins crash the CLI.
const { spawnSync } = require("node:child_process")

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

const queue = []
const titled = new Set()
const started = new Map()

function push(ctx, ev, now) {
  if (!ev.session) return
  ev.agent = AGENT
  ev.integration = "plugin"
  ev.cwd = ev.cwd || (ctx && ctx.cwd) || process.cwd()
  ev.ts = ev.ts || Date.now()
  queue.push(ev)
  if (now || queue.length >= 50) send()
}

// `vibetime ingest` only appends to a local queue file, so this is fast.
function send() {
  if (!queue.length) return
  const body = queue.splice(0).map((e) => JSON.stringify(e)).join("\n") + "\n"
  try {
    spawnSync(BIN, ["ingest", "--agent", AGENT], { input: body, stdio: ["pipe", "ignore", "ignore"], timeout: 2500, windowsHide: true })
  } catch {}
}

module.exports = {
  name: "vibetime",
  userPrompt(prompt, opts) {
    try {
      const sid = opts && opts.sessionId
      if (sid) {
        started.set(sid, Date.now())
        const ev = { type: "prompt", session: sid }
        if (!titled.has(sid) && typeof prompt === "string" && prompt.trim()) {
          titled.add(sid)
          ev.title = prompt.replace(/\s+/g, " ").trim().slice(0, 80)
        }
        push(this, ev, true)
      }
    } catch {}
    return prompt
  },
  toolResult(result, opts) {
    try {
      const call = (opts && opts.toolUse) || {}
      push(this, {
        id: call.callId ? "neovate-t-" + call.callId : undefined,
        type: "tool",
        session: opts && opts.sessionId,
        tool: call.name || "tool",
        tool_input: call.params || {},
        error: !!(result && result.isError),
      })
    } catch {}
    return result
  },
  stop(opts) {
    try {
      const sid = opts && opts.sessionId
      const u = (opts && opts.usage) || {}
      const t0 = started.get(sid)
      push(
        this,
        {
          type: "turn_end",
          session: sid,
          model: opts.model || undefined,
          tokens: u.promptTokens || u.completionTokens ? { input: u.promptTokens || 0, output: u.completionTokens || 0 } : undefined,
          duration_ms: opts.duration || (t0 ? Math.max(0, Date.now() - t0) : undefined),
          error: !!(opts.result && opts.result.success === false && opts.result.error && opts.result.error.type !== "canceled"),
        },
        true,
      )
      started.delete(sid)
    } catch {}
  },
  destroy() {
    try {
      send()
    } catch {}
  },
}
