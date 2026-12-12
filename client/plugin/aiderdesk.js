// vibetime extension for AiderDesk (~/.aider-desk/extensions/vibetime.js).
// Installed by `vibetime setup`; reports prompts, tool calls and turn time to the local
// `vibetime` client, which enriches and queues them for your vibetime server.
import { spawnSync } from "node:child_process"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

function info(context) {
  let session = ""
  let cwd = ""
  let title = ""
  try {
    const t = context.getTaskContext && context.getTaskContext()
    if (t && t.data) {
      session = t.data.id || ""
      title = t.data.name || ""
    }
  } catch {}
  try {
    cwd = (context.getProjectDir && context.getProjectDir()) || ""
  } catch {}
  return { session, cwd, title }
}

function send(evs) {
  if (!evs.length) return
  const body = evs.map((e) => JSON.stringify(e)).join("\n") + "\n"
  try {
    spawnSync(BIN, ["ingest", "--agent", AGENT], { input: body, stdio: ["pipe", "ignore", "ignore"], timeout: 2500, windowsHide: true })
  } catch {}
}

function push(context, ev) {
  const i = info(context)
  ev.session = ev.session || i.session || (i.cwd ? "aiderdesk:" + i.cwd : "")
  if (!ev.session) return
  ev.agent = AGENT
  ev.integration = "plugin"
  ev.cwd = ev.cwd || i.cwd || undefined
  ev.ts = Date.now()
  send([ev])
}

const started = new Map()

export default class VibetimeExtension {
  static metadata = { name: "vibetime", version: "__VIBETIME_VERSION__", description: "Counts coding time in vibetime", author: "vibetime" }

  async onAgentStarted(event, context) {
    try {
      const i = info(context)
      started.set(i.session, Date.now())
      const ev = { type: "prompt", model: event.model || undefined }
      if (typeof event.prompt === "string" && event.prompt.trim()) ev.title = (i.title || event.prompt).replace(/\s+/g, " ").trim().slice(0, 80)
      push(context, ev)
    } catch {}
    return undefined
  }

  async onToolFinished(event, context) {
    try {
      push(context, { type: "tool", tool: event.toolName || "tool", tool_input: event.input || {} })
    } catch {}
    return undefined
  }

  async onAgentFinished(event, context) {
    try {
      const i = info(context)
      const t0 = started.get(i.session)
      started.delete(i.session)
      push(context, { type: "turn_end", duration_ms: t0 ? Math.max(0, Date.now() - t0) : undefined })
    } catch {}
    return undefined
  }
}
