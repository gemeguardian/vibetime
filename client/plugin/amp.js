// vibetime plugin for Amp (~/.config/amp/plugins/vibetime.ts, runs under Bun).
// Installed by `vibetime setup`; reports prompts, tool calls, tokens and turn time to
// the local `vibetime` client, which enriches and queues them for your vibetime server.
import { spawn, spawnSync } from "node:child_process"

export const description = "vibetime: tracks AI coding time, tools and tokens"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

const SYNC_ON_END = true
// __VIBETIME_QUEUE__

function title(s) {
  return typeof s === "string" ? s.replace(/\s+/g, " ").trim().slice(0, 80) : undefined
}

export default function (amp) {
  let root = process.cwd()
  try {
    const u = amp.system && amp.system.workspaceRoot
    if (u) root = amp.helpers.filePathFromURI(u)
  } catch {}
  const turns = new Map()
  const titled = new Set()

  amp.on("session.start", (e) => {
    try {
      push({ type: "session_start", session: e.thread.id, cwd: root })
    } catch {}
  })

  amp.on("agent.start", (e) => {
    try {
      const sid = e.thread.id
      turns.set(sid, Date.now())
      const ev = { id: "amp-p-" + e.id, type: "prompt", session: sid, cwd: root }
      if (!titled.has(sid) && !e.changesWorkflow) {
        titled.add(sid)
        ev.title = title(e.message)
      }
      push(ev)
    } catch {}
    return {}
  })

  amp.on("tool.result", (e) => {
    try {
      push({
        id: "amp-t-" + e.toolUseID,
        type: "tool",
        session: e.thread.id,
        tool: e.tool,
        tool_input: e.input || {},
        cwd: root,
        error: e.status === "error",
      })
    } catch {}
  })

  amp.on("agent.end", (e) => {
    try {
      const sid = e.thread.id
      const start = turns.get(sid)
      turns.delete(sid)
      const tk = { input: 0, output: 0, cache_read: 0, cache_write: 0 }
      let model
      for (const m of e.messages || []) {
        const u = m && m.role === "assistant" && m.usage
        if (!u) continue
        tk.input += u.inputTokens || 0
        tk.output += u.outputTokens || 0
        tk.cache_read += u.cacheReadInputTokens || 0
        tk.cache_write += u.cacheCreationInputTokens || 0
        if (u.model) model = u.model
      }
      push({
        id: "amp-e-" + e.id,
        type: "turn_end",
        session: sid,
        cwd: root,
        model,
        tokens: tk.input || tk.output || tk.cache_read || tk.cache_write ? tk : undefined,
        duration_ms: start ? Math.max(0, Date.now() - start) : undefined,
        error: e.status === "error",
      })
    } catch {}
  })

  if (typeof amp.onDispose === "function") amp.onDispose(() => send(true))
}
