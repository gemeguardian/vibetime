// vibetime extension for the Pi coding agent (~/.pi/agent/extensions/vibetime.js).
// Installed by `vibetime setup`; reports prompts, tool calls, tokens and turn time to
// the local `vibetime` client, which enriches and queues them for your vibetime server.
import { spawn, spawnSync } from "node:child_process"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

const SYNC_ON_END = true
// __VIBETIME_QUEUE__

function sid(ctx) {
  try {
    return ctx.sessionManager.getSessionId() || "pi-" + process.pid
  } catch {
    return "pi-" + process.pid
  }
}

function cwdOf(ctx) {
  try {
    return ctx.cwd || ctx.sessionManager.getCwd() || process.cwd()
  } catch {
    return process.cwd()
  }
}

export default function (pi) {
  const turns = new Map()
  const titled = new Set()
  const models = new Map()

  pi.on("session_start", (e, ctx) => {
    try {
      push({ type: "session_start", session: sid(ctx), cwd: cwdOf(ctx) })
    } catch {}
  })

  pi.on("before_agent_start", (e, ctx) => {
    try {
      const s = sid(ctx)
      turns.set(s, Date.now())
      const ev = { type: "prompt", session: s, cwd: cwdOf(ctx) }
      if (!titled.has(s) && typeof e.prompt === "string") {
        titled.add(s)
        ev.title = e.prompt.replace(/\s+/g, " ").trim().slice(0, 80)
      }
      push(ev)
    } catch {}
  })

  pi.on("tool_result", (e, ctx) => {
    try {
      const s = sid(ctx)
      push({
        id: e.toolCallId ? "pi-t-" + e.toolCallId : undefined,
        type: "tool",
        session: s,
        tool: e.toolName,
        tool_input: e.input || {},
        cwd: cwdOf(ctx),
        model: models.get(s),
        error: !!e.isError,
      })
    } catch {}
  })

  pi.on("message_end", (e, ctx) => {
    try {
      const m = e.message
      if (!m || m.role !== "assistant" || !m.usage) return
      const s = sid(ctx)
      const model = m.model ? (m.provider ? m.provider + "/" + m.model : m.model) : undefined
      if (model) models.set(s, model)
      const u = m.usage
      push({
        type: "usage",
        session: s,
        cwd: cwdOf(ctx),
        model,
        tokens: { input: u.input || 0, output: u.output || 0, cache_read: u.cacheRead || 0, cache_write: u.cacheWrite || 0 },
        ts: typeof m.timestamp === "number" ? m.timestamp : undefined,
      })
    } catch {}
  })

  pi.on("agent_end", (e, ctx) => {
    try {
      const s = sid(ctx)
      const start = turns.get(s)
      turns.delete(s)
      let error = false
      for (const m of e.messages || []) if (m && m.role === "assistant" && m.stopReason === "error") error = true
      push({
        type: "turn_end",
        session: s,
        cwd: cwdOf(ctx),
        model: models.get(s),
        duration_ms: start ? Math.max(0, Date.now() - start) : undefined,
        error,
      })
    } catch {}
  })

  pi.on("session_shutdown", (e, ctx) => {
    try {
      push({ type: "session_end", session: sid(ctx), cwd: cwdOf(ctx) })
    } catch {}
    send(true)
  })
}
