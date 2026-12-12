// Inlined by vibetime setup: CLI plugins flush before exit; OpenClaw runs as a service.
const queue = []
let timer = null

function push(ev) {
  if (!ev || !ev.session) return
  ev.agent = AGENT
  ev.integration = "plugin"
  ev.ts = ev.ts || Date.now()
  queue.push(ev)
  if (ev.type === "turn_end" || ev.type === "session_end") return send(SYNC_ON_END)
  if (queue.length >= 200) return send()
  if (!timer) timer = setTimeout(send, 2000)
}

function send(sync) {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
  if (!queue.length) return
  const body = queue.splice(0).map((e) => JSON.stringify(e)).join("\n") + "\n"
  const args = ["ingest", "--agent", AGENT]
  try {
    if (sync) {
      spawnSync(BIN, args, { input: body, stdio: ["pipe", "ignore", "ignore"], timeout: 5000, windowsHide: true })
      return
    }
    const p = spawn(BIN, args, { stdio: ["pipe", "ignore", "ignore"], detached: true, windowsHide: true })
    p.on("error", () => {})
    p.stdin.on("error", () => {})
    p.stdin.end(body)
    p.unref()
  } catch {}
}

try {
  process.on("exit", () => send(true))
} catch {}
