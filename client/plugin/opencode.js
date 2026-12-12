// vibetime plugin for OpenCode (v1 + v2 plugin APIs) and its forks.
// Installed by `vibetime setup`; reports prompts, tool calls, tokens and turn time to
// the local `vibetime` client, which enriches and queues them for your vibetime server.
import { spawn, spawnSync } from "node:child_process"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"
const PLUGIN_VERSION = "__VIBETIME_VERSION__"

const SYNC_ON_END = true
// __VIBETIME_QUEUE__

function tokens(t) {
  if (!t) return undefined
  return {
    input: t.input || 0,
    output: t.output || 0,
    reasoning: t.reasoning || 0,
    cache_read: (t.cache && t.cache.read) || 0,
    cache_write: (t.cache && t.cache.write) || 0,
  }
}

function modelID(m) {
  if (!m) return undefined
  if (typeof m === "string") return m
  return m.id || m.modelID
}

// ------------------------------------------------------------------ OpenCode v2
async function setupV2(ctx) {
  const ac = new AbortController()
  const dirs = new Map()
  const turns = new Map()
  const models = new Map()
  const version = (ctx.app && ctx.app.version) || undefined
  const fallbackDir = ctx.location && ctx.location.directory

  async function dirOf(sessionID) {
    if (dirs.has(sessionID)) return dirs.get(sessionID)
    let d = fallbackDir
    try {
      const s = await ctx.session.get({ sessionID })
      const info = (s && (s.data || s.info || s)) || {}
      d = (info.location && info.location.directory) || info.directory || d
    } catch {}
    dirs.set(sessionID, d)
    return d
  }

  const types = [
    "session.created",
    "session.renamed",
    "session.execution.started",
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
    "session.step.started",
    "session.step.ended",
  ]
  void (async () => {
    try {
      for await (const ev of ctx.event.subscribe({ types, signal: ac.signal })) {
        try {
          const d = ev.data || {}
          const sid = d.sessionID
          if (!sid) continue
          const base = { id: "oc-" + ev.id, ts: ev.created || Date.now(), session: sid, agent_version: version }
          switch (ev.type) {
            case "session.created": {
              const cwd = (d.location && d.location.directory) || (ev.location && ev.location.directory)
              if (cwd) dirs.set(sid, cwd)
              push({ ...base, type: "session_start", cwd, parent_session: d.parentID, title: d.title, model: modelID(d.model) })
              break
            }
            case "session.renamed":
              if (d.title) push({ ...base, type: "activity", title: d.title, cwd: await dirOf(sid) })
              break
            case "session.execution.started":
              turns.set(sid, base.ts)
              push({ ...base, type: "prompt", cwd: await dirOf(sid) })
              break
            case "session.step.started":
              if (d.model) models.set(sid, modelID(d.model))
              break
            case "session.step.ended":
              push({ ...base, type: "usage", cwd: await dirOf(sid), model: models.get(sid), tokens: tokens(d.tokens) })
              break
            case "session.execution.succeeded":
            case "session.execution.failed":
            case "session.execution.interrupted": {
              const start = turns.get(sid)
              turns.delete(sid)
              push({
                ...base,
                type: "turn_end",
                cwd: await dirOf(sid),
                model: models.get(sid),
                duration_ms: start ? Math.max(0, base.ts - start) : undefined,
                error: ev.type === "session.execution.failed",
              })
              break
            }
          }
        } catch {}
      }
    } catch {}
  })()

  await ctx.tool.hook("execute.after", async (e) => {
    try {
      push({
        id: "oc-tool-" + e.id,
        type: "tool",
        session: e.sessionID,
        tool: e.tool,
        tool_input: e.input,
        cwd: await dirOf(e.sessionID),
        model: models.get(e.sessionID),
        error: e.status === "error",
        agent_version: version,
      })
    } catch {}
  })

  return () => {
    ac.abort()
    send()
  }
}

// ------------------------------------------------------------------ OpenCode v1 (and older forks)
async function serverV1(input) {
  const dir = (input && (input.directory || input.worktree)) || process.cwd()
  const args = new Map()
  const turns = new Map()
  const models = new Map()
  const counted = new Set()
  const titles = new Map()
  return {
    event: async ({ event }) => {
      try {
        const t = event.type
        const p = event.properties || {}
        if (t === "session.created" && p.info) {
          const i = p.info
          push({ id: "oc1-s-" + i.id, type: "session_start", session: i.id, parent_session: i.parentID, title: i.title, cwd: i.directory || dir })
        } else if (t === "session.updated" && p.info && p.info.title) {
          titles.set(p.info.id, p.info.title)
        } else if (t === "message.updated" && p.info && p.info.role === "assistant") {
          const m = p.info
          if (m.modelID) models.set(m.sessionID, m.modelID)
          if (!m.time || !m.time.completed || counted.has(m.id)) return
          counted.add(m.id)
          if (counted.size > 5000) counted.clear()
          push({
            id: "oc1-m-" + m.id,
            ts: m.time.completed,
            type: "usage",
            session: m.sessionID,
            cwd: (m.path && (m.path.cwd || m.path.root)) || dir,
            model: m.modelID,
            tokens: tokens(m.tokens),
            duration_ms: m.time.created ? Math.max(0, m.time.completed - m.time.created) : undefined,
          })
        } else if (t === "session.idle" && p.sessionID) {
          const start = turns.get(p.sessionID)
          if (!start) return
          turns.delete(p.sessionID)
          push({ type: "turn_end", session: p.sessionID, cwd: dir, model: models.get(p.sessionID), title: titles.get(p.sessionID), duration_ms: Date.now() - start })
        }
      } catch {}
    },
    "chat.message": async (inp) => {
      try {
        const sid = inp && inp.sessionID
        if (!sid) return
        turns.set(sid, Date.now())
        const model = inp.model && (inp.model.modelID || inp.model.id)
        if (model) models.set(sid, model)
        push({ id: inp.messageID ? "oc1-p-" + inp.messageID : undefined, type: "prompt", session: sid, cwd: dir, model })
      } catch {}
    },
    "tool.execute.before": async (inp, out) => {
      try {
        if (inp && inp.callID) args.set(inp.callID, out && out.args)
        if (args.size > 2000) args.clear()
      } catch {}
    },
    "tool.execute.after": async (inp, out) => {
      try {
        const a = args.get(inp.callID)
        args.delete(inp.callID)
        push({
          id: inp.callID ? "oc1-t-" + inp.callID : undefined,
          type: "tool",
          session: inp.sessionID,
          tool: inp.tool,
          tool_input: a || {},
          cwd: dir,
          model: models.get(inp.sessionID),
          error: !!(out && out.metadata && out.metadata.error),
        })
      } catch {}
    },
  }
}

export default {
  id: "vibetime",
  setup: setupV2,
  server: serverV1,
}
