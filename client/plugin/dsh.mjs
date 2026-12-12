// vibetime plugin for DeepSeek Harness (dsh), mounted machine-wide from $DSH_HOME/cordis.patch.yml.
// Installed by `vibetime setup`; reports sessions, prompts, tool calls and turn ends to the
// local `vibetime` client, which enriches and queues them for your vibetime server.
import { spawn } from "node:child_process"

const BIN = "__VIBETIME_BIN__"
const AGENT = "__VIBETIME_AGENT__"

export const name = "vibetime"

const titled = new Set()

function send(ev) {
  if (!ev.session) return
  ev.agent = AGENT
  ev.integration = "plugin"
  ev.ts = Date.now()
  ev.cwd = ev.cwd || process.cwd()
  try {
    // `vibetime ingest` only appends to a local queue file, so this is fast; never block the agent.
    const p = spawn(BIN, ["ingest", "--agent", AGENT], { stdio: ["pipe", "ignore", "ignore"], windowsHide: true })
    p.on("error", () => {})
    p.stdin.on("error", () => {})
    p.stdin.end(JSON.stringify(ev) + "\n")
    p.unref()
  } catch {}
}

function sid(agent) {
  try { return agent && agent.session && agent.session.header && agent.session.header.id } catch { return undefined }
}

function text(blocks) {
  try {
    return (blocks || []).filter((b) => b && b.type === "text").map((b) => b.text).join("")
  } catch { return "" }
}

export function apply(ctx) {
  const cwd = (agent) => {
    try { return ctx.get("workingDirectory")?.get(agent.session) } catch { return undefined }
  }

  ctx.on("agent/created", ({ agent }) => {
    send({ type: "session_start", session: sid(agent), cwd: cwd(agent) })
  })

  ctx.on("agent/pre-step", async ({ agent, messages }, next) => {
    try {
      if (messages && messages.length) {
        const s = sid(agent)
        const ev = { type: "prompt", session: s, cwd: cwd(agent) }
        const t = text(messages.flatMap((m) => m.content || [])).replace(/\s+/g, " ").trim()
        if (t && s && !titled.has(s)) {
          titled.add(s)
          ev.title = t.slice(0, 80)
        }
        send(ev)
      }
    } catch {}
    return next()
  })

  ctx.on("tools/post-execute", async (exec, result, next) => {
    try {
      send({
        id: exec.callId ? "dsh-t-" + exec.callId : undefined,
        type: "tool", session: sid(exec.agent), cwd: exec.agent && cwd(exec.agent),
        tool: exec.name || "tool", tool_input: exec.arguments || {},
        error: !!(result && result.isError),
      })
    } catch {}
    return next()
  })

  ctx.on("agent/turn-stopping", ({ agent }) => {
    send({ type: "turn_end", session: sid(agent), cwd: cwd(agent) })
  })
}
