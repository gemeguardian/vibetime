// vibetime plugin for OpenClaw (~/.openclaw/vibetime-plugin/index.js).
// Installed by `vibetime setup` (plugins.load.paths + plugins.entries.vibetime in openclaw.json).
// Counts only active agent runs: prompt -> model calls/tools -> end, one vibetime session per chat.
import { spawn, spawnSync } from "node:child_process"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

const SYNC_ON_END = false
// __VIBETIME_QUEUE__

const cwds = new Map()
const models = new Map()
const turns = new Map()
const titled = new Set()

function sid(e, ctx) {
  const s = (ctx && (ctx.sessionId || ctx.sessionKey)) || (e && (e.sessionId || e.sessionKey))
  return s ? String(s) : ""
}

function cwdOf(s, ctx) {
  if (ctx && ctx.workspaceDir) cwds.set(s, ctx.workspaceDir)
  return cwds.get(s)
}

function on(api, name, fn) {
  try {
    api.on(name, (e, ctx) => {
      try {
        fn(e || {}, ctx || {})
      } catch {}
    })
  } catch {}
}

export default {
  id: "vibetime",
  name: "vibetime",
  description: "Reports agent runs and tool calls to vibetime.",
  configSchema: {
    safeParse: (value) => ({ success: true, data: value }),
    jsonSchema: { type: "object", additionalProperties: true, properties: {} },
  },
  register(api) {
    on(api, "session_start", (e, ctx) => {
      const s = sid(e, ctx)
      push({ type: "session_start", session: s, cwd: cwdOf(s, ctx) })
    })

    on(api, "before_agent_run", (e, ctx) => {
      const s = sid(e, ctx)
      if (!s) return
      turns.set(s, Date.now())
      if (ctx.modelId) models.set(s, ctx.modelProviderId ? ctx.modelProviderId + "/" + ctx.modelId : ctx.modelId)
      const ev = { type: "prompt", session: s, cwd: cwdOf(s, ctx), model: models.get(s) }
      if (!titled.has(s) && typeof e.prompt === "string") {
        titled.add(s)
        ev.title = e.prompt.replace(/\s+/g, " ").trim().slice(0, 80)
      }
      push(ev)
    })

    on(api, "model_call_ended", (e, ctx) => {
      const s = sid(e, ctx)
      if (!s) return
      if (e.model) models.set(s, e.provider ? e.provider + "/" + e.model : e.model)
      push({ type: "activity", session: s, cwd: cwdOf(s, ctx), model: models.get(s) })
    })

    on(api, "after_tool_call", (e, ctx) => {
      const s = sid(e, ctx)
      push({
        id: e.toolCallId ? "oc-t-" + e.toolCallId : undefined,
        type: "tool",
        session: s,
        tool: e.toolName || ctx.toolName,
        tool_input: e.params || {},
        cwd: cwdOf(s, ctx),
        model: models.get(s),
        error: !!e.error,
      })
    })

    on(api, "agent_end", (e, ctx) => {
      const s = sid(e, ctx)
      if (!s) return
      const start = turns.get(s)
      turns.delete(s)
      push({
        type: "turn_end",
        session: s,
        cwd: cwdOf(s, ctx),
        model: models.get(s),
        duration_ms: e.durationMs || (start ? Math.max(0, Date.now() - start) : undefined),
        error: e.success === false,
      })
    })

    on(api, "session_end", (e, ctx) => {
      const s = sid(e, ctx)
      push({ type: "session_end", session: s, cwd: cwdOf(s, ctx) })
      cwds.delete(s)
      models.delete(s)
      titled.delete(s)
    })
  },
}
