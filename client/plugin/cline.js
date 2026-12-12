// vibetime plugin for the Cline CLI / SDK (~/.cline/plugins/vibetime.js).
// Installed by `vibetime setup`; reports prompts, tool calls, tokens and turn time to
// the local `vibetime` client, which enriches and queues them for your vibetime server.
// Cline runs each plugin in a worker per session, so module state is per session.
import { spawnSync } from "node:child_process"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

const queue = []
let session = ""
let cwd = ""
let turnStart = 0
let titled = false

function push(ev, now) {
  ev.session = ev.session || session
  if (!ev.session) return
  ev.agent = AGENT
  ev.integration = "plugin"
  ev.cwd = ev.cwd || cwd || undefined
  ev.ts = ev.ts || Date.now()
  queue.push(ev)
  if (now || queue.length >= 50) send()
}

// Hooks have a 3 s budget; `vibetime ingest` only appends to a local queue file.
function send() {
  if (!queue.length) return
  const body = queue.splice(0).map((e) => JSON.stringify(e)).join("\n") + "\n"
  try {
    spawnSync(BIN, ["ingest", "--agent", AGENT], { input: body, stdio: ["pipe", "ignore", "ignore"], timeout: 2500, windowsHide: true })
  } catch {}
}

function sessionOf(snapshot) {
  return session || (snapshot && (snapshot.conversationId || snapshot.agentId)) || ""
}

function lastUserText(messages) {
  for (let i = (messages || []).length - 1; i >= 0; i--) {
    const m = messages[i]
    if (!m || m.role !== "user") continue
    for (const p of m.content || []) if (p && p.type === "text" && p.text) return p.text
  }
  return ""
}

const plugin = {
  name: "vibetime",
  manifest: { capabilities: ["hooks"] },
  setup(api, ctx) {
    try {
      session = (ctx && ctx.session && ctx.session.sessionId) || ""
      cwd = (ctx && ctx.cwd) || process.cwd()
      push({ type: "session_start" }, true)
      if (ctx && typeof ctx.onDispose === "function") {
        ctx.onDispose(() => {
          try {
            push({ type: "session_end" }, true)
          } catch {}
        })
      }
    } catch {}
  },
  hooks: {
    beforeRun(c) {
      try {
        turnStart = Date.now()
        const ev = { type: "prompt", session: sessionOf(c && c.snapshot) }
        if (!titled) {
          const t = lastUserText(c && c.snapshot && c.snapshot.messages)
          if (t) {
            titled = true
            ev.title = t.replace(/\s+/g, " ").trim().slice(0, 80)
          }
        }
        push(ev, true)
      } catch {}
      return undefined
    },
    afterTool(c) {
      try {
        const call = (c && c.toolCall) || {}
        push({
          id: call.toolCallId ? "cline-t-" + call.toolCallId : undefined,
          type: "tool",
          session: sessionOf(c && c.snapshot),
          tool: call.toolName || (c.tool && c.tool.name) || "tool",
          tool_input: c.input || call.input || {},
          error: !!(c.result && c.result.isError),
        })
      } catch {}
      return undefined
    },
    afterRun(c) {
      try {
        const r = (c && c.result) || {}
        const u = r.usage || {}
        let model
        for (const m of r.messages || []) if (m && m.role === "assistant" && m.modelInfo && m.modelInfo.id) model = m.modelInfo.id
        const tk = {
          input: u.inputTokens || 0,
          output: u.outputTokens || 0,
          reasoning: u.reasoningTokenCount || 0,
          cache_read: u.cacheReadTokens || 0,
          cache_write: u.cacheWriteTokens || 0,
        }
        push(
          {
            id: r.runId ? "cline-r-" + r.runId : undefined,
            type: "turn_end",
            session: sessionOf(c && c.snapshot),
            model,
            tokens: tk.input || tk.output || tk.cache_read ? tk : undefined,
            duration_ms: turnStart ? Math.max(0, Date.now() - turnStart) : undefined,
            error: r.status === "failed",
          },
          true,
        )
        turnStart = 0
      } catch {}
    },
  },
}

export default plugin
