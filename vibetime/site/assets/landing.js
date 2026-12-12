// vibetime — public landing. The sample week is local, never an account lookup.
import {
  $, $$, RM, esc, brand, agentIcon, initTheme, initNav, durText,
  initTooltips, toast, copyIcons, hydrate,
} from "./common.js"
import { t as L, LOCALE, onLanguageChange } from "./i18n.js"

const agents = () => ({
  hooks: [
    ["claude-code", "Claude Code"], ["codex", "Codex CLI"], ["cursor", "Cursor"], ["gemini-cli", "Gemini CLI"],
    ["antigravity", "Antigravity"], ["copilot", "Copilot CLI"], ["vscode", "VS Code Copilot"], ["windsurf", "Windsurf / Devin Desktop"],
    ["qwen-code", "Qwen Code"], ["factory-droid", "Factory Droid"], ["augment", "Augment"], ["qoder", "Qoder"],
    ["codebuddy", "CodeBuddy"], ["letta", "Letta Code"], ["grok-cli", "Grok CLI"], ["crush", "Crush"],
    ["mistral-vibe", "Mistral Vibe"], ["kiro-cli", "Kiro CLI"], ["kiro", "Kiro IDE"], ["gitlab-duo", "GitLab Duo"],
    ["claw-code", "Claw Code"], ["xum", "Xum"], ["pool", "Poolside"], ["muse-code", "Muse Code"],
    ["devin", "Devin"], ["iflow", "iFlow CLI"], ["cortex-code", "Cortex Code"], ["tabnine", "Tabnine CLI"],
    ["firebender", "Firebender"], ["kimi-cli", "Kimi Code"], ["aider", "Aider"], ["zcode", "ZCode"],
    ["command-code", "Command Code"], ["deepagents", "Deep Agents"], ["openhands", "OpenHands CLI"],
    ["bob", "IBM Bob"], ["autohand", "Autohand"], ["open-interpreter", "Open Interpreter"], ["reasonix", "DeepSeek Reasonix"],
    ["deepcode", "DeepCode"], ["openharness", "OpenHarness"], ["jcode", "jcode"],
    ["codewhale", "Codewhale"], ["claurst", "Claurst"], ["qoder-cn", "Qoder CN"],
    ["cline", "Cline"], ["continue", "Continue"], ["goose", "Goose"], ["kode", "Kode"],
    ["junie", "Junie"], ["grok-build", "Grok Build"], ["rovodev", "Rovo Dev"],
    ["trae", "Trae"], ["trae-cn", "Trae CN"], ["claude-desktop-code", "Claude Desktop (Code)"],
  ],
  plugin: [["opencode", "OpenCode"], ["kilo", "Kilo Code"], ["amp", "Amp"], ["pi", "Pi"], ["cline-cli", "Cline CLI"], ["neovate", "Neovate Code"], ["aiderdesk", "AiderDesk"], ["gptme", "gptme"], ["deepseek-harness", "DeepSeek Harness"], ["oh-my-pi", "oh-my-pi"], ["mimo-code", "MiMo Code"], ["openclaw", "OpenClaw"], ["hermes", "Hermes Agent"]],
  mcp: [
    ["every-code", "Every Code"], ["roo-code", "Roo Code"], ["zoo-code", "Zoo Code"], ["zed", "Zed"],
    ["warp", "Warp"], ["codebuff", "Codebuff"],
    ["claude-desktop", L("Claude Desktop (чат)", "Claude Desktop (chat)")], ["visual-studio", "Visual Studio"], ["mastra-code", "Mastra Code"],
    ["amazon-q", "Amazon Q"],
    ["blackbox", "Blackbox CLI"], ["pochi", "Pochi"], ["forge", "ForgeCode"], ["jetbrains-ai", "JetBrains AI"], ["refact", "Refact.ai"], ["copilot-jetbrains", "Copilot JetBrains"], ["copilot-xcode", "Copilot Xcode"],
    ["custom", L("любой MCP", "any MCP")],
  ],
})
const ORIGIN = location.origin
const CMDS = {
  unix: `curl -fsSL ${ORIGIN}/install.sh | sh`,
  windows: `irm ${ORIGIN}/install.ps1 | iex`,
}
let os = /Win/.test(navigator.platform || navigator.userAgent) ? "windows" : "unix"
const TOP = ["claude-code", "codex", "cursor", "gemini-cli", "copilot", "vscode", "windsurf", "deepseek-harness", "opencode", "kiro", "cline",
  "zed", "antigravity", "roo-code", "kilo", "amp", "junie", "jetbrains-ai", "qwen-code", "augment", "continue", "goose",
  "factory-droid", "trae", "claude-desktop", "aider", "visual-studio", "amazon-q", "kiro-cli", "openhands", "crush"]

// A disclosure, not a modal: keep normal links and native fragment history.
// The same nav is used on both layouts; CSS decides when the toggle is visible.
function initMenu() {
  const header = $(".nav"), toggle = $("#menu-toggle"), nav = $("#main-nav")
  const links = $$("a", nav)
  const sections = links.filter(a => a.hash).map(a => [a, $(a.hash)])
  let compact = false, open = false

  function setOpen(next) {
    open = compact && next
    nav.inert = compact && !open
    header.classList.toggle("menu-open", open)
    toggle.setAttribute("aria-expanded", String(open))
    toggle.setAttribute("aria-label", open ? L("Закрыть меню", "Close menu") : L("Открыть меню", "Open menu"))
  }
  function layout() {
    const narrow = toggle.getClientRects().length > 0
    if (compact === narrow) return
    compact = narrow
    if (compact && nav.contains(document.activeElement)) toggle.focus({preventScroll: true})
    setOpen(false)
  }
  toggle.hidden = false
  header.classList.add("menu-ready")
  layout()
  onLanguageChange(() => setOpen(open))
  addEventListener("resize", layout)
  toggle.addEventListener("click", () => {
    setOpen(!open)
    if (open) {
      nav.scrollTop = 0
      links[0].focus({preventScroll: true})
    }
  })
  header.addEventListener("keydown", e => {
    if (open && e.key === "Escape") {
      e.preventDefault()
      setOpen(false)
      toggle.focus({preventScroll: true})
      return
    }
    if (!compact || (e.target !== toggle && !nav.contains(e.target))) return
    const index = links.indexOf(e.target)
    const last = links.length - 1
    if (e.key === "Tab" && e.shiftKey && index === 0) {
      e.preventDefault()
      setOpen(false)
      toggle.focus({preventScroll: true})
      return
    }
    const next = {ArrowDown: index === last ? 0 : index + 1, ArrowUp: index <= 0 ? last : index - 1, Home: 0, End: last}[e.key]
    if (typeof next !== "number" || (!open && !e.key.startsWith("Arrow"))) return
    e.preventDefault()
    setOpen(true)
    links[next].focus()
  })
  const dismiss = e => {
    if (open && !nav.contains(e.target) && !toggle.contains(e.target)) setOpen(false)
  }
  document.addEventListener("pointerdown", dismiss)
  document.addEventListener("focusin", dismiss)
  document.addEventListener("click", e => {
    const link = e.target.closest("a[href]")
    if (!link || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
    if (open) setOpen(false)
    if (!link.getAttribute("href").startsWith("#")) return
    const target = document.getElementById(link.hash.slice(1))
    if (!target) return
    // Open the destination before the browser measures the fragment scroll.
    if (target.matches(".faq details")) setFaq(target, true, false)
    // Let the browser update the URL and scroll, then move keyboard focus.
    const focus = target.matches("#preview") ? $("#days [aria-pressed=true]") : $("h1,h2,summary", target)
    if (focus) {
      if (focus.matches("h1,h2")) focus.tabIndex = -1
      requestAnimationFrame(() => focus.focus({preventScroll: true}))
    }
  })
  let current = null
  function markLocation() {
    const edge = header.getBoundingClientRect().bottom
    const atEnd = scrollY + innerHeight >= document.documentElement.scrollHeight - 2
    let active = null
    for (const [link, section] of sections) {
      const top = section.getBoundingClientRect().top
      if ((atEnd && scrollY > 0) || top <= edge + 32) active = link
      // On taller screens the final two anchors can share a scroll position.
      if (atEnd && link.hash === location.hash && top >= edge) {
        active = link
        break
      }
    }
    if (active === current) return
    current?.removeAttribute("aria-current")
    active?.setAttribute("aria-current", "location")
    current = active
  }
  addEventListener("hashchange", () => {
    if (open) setOpen(false)
    markLocation()
  })
  addEventListener("scroll", markLocation, {passive: true})
  if (window.ResizeObserver) new ResizeObserver(markLocation).observe($("#main"))
  markLocation()
}

const faqMotion = new WeakMap()
const faqReduced = matchMedia("(prefers-reduced-motion: reduce)")

function clearFaqMotion(details, motion) {
  faqMotion.delete(details)
  motion.animation.cancel()
  for (const element of motion.muted) element.inert = false
  delete details.dataset.faqMotion
}

function setFaq(details, open, animate = true) {
  const previous = faqMotion.get(details)
  if (!previous && details.open === open) return
  const summary = $(":scope > summary", details)
  const moving = animate && !faqReduced.matches && typeof details.animate === "function"
  // Read the currently displayed height before interrupting a previous move.
  const from = moving ? details.getBoundingClientRect().height : 0
  if (previous) clearFaqMotion(details, previous)
  if (!moving) {
    details.open = open
    return
  }

  // Keep the native answer rendered during closing. Animate the whole
  // details box so the following questions move with it, even on browsers
  // that don't animate ::details-content or interpolate auto sizes.
  details.open = true
  const styles = getComputedStyle(details)
  const edge = ["borderTopWidth", "borderBottomWidth", "paddingTop", "paddingBottom"]
    .reduce((sum, property) => sum + (parseFloat(styles[property]) || 0), 0)
  const to = open ? details.getBoundingClientRect().height : summary.getBoundingClientRect().height + edge
  const range = Math.abs(to - from)
  if (range < 1) {
    details.open = open
    return
  }

  details.dataset.faqMotion = open ? "opening" : "closing"
  const muted = open ? [] : [...details.children].filter(element => element !== summary && !element.inert)
  if (muted.some(element => element.contains(document.activeElement))) summary.focus({preventScroll: true})
  for (const element of muted) element.inert = true
  const animation = details.animate([{ height: `${from}px` }, { height: `${to}px` }], {
    duration: Math.min(370, 165 + range),
    easing: open ? "cubic-bezier(.25,.55,.3,1)" : "cubic-bezier(.36,.06,.3,1)",
    fill: "both",
  })
  const motion = { open, animation, muted }
  faqMotion.set(details, motion)
  animation.onfinish = () => {
    if (faqMotion.get(details) !== motion) return
    details.open = open
    clearFaqMotion(details, motion)
  }
}

function initFaq() {
  const rows = $$(".faq details")
  // Keep shared question links open on reload or history navigation.
  function revealQuestion() {
    const question = rows.find(row => row.id && "#" + row.id === location.hash)
    if (question) setFaq(question, true, false)
  }
  revealQuestion()
  addEventListener("hashchange", revealQuestion)
  for (const details of rows) {
    const summary = $(":scope > summary", details)
    summary.addEventListener("click", event => {
      if (event.defaultPrevented || event.button !== 0 || event.target.closest("a, button, input, select, textarea")) return
      const motion = faqMotion.get(details)
      if (!motion && (faqReduced.matches || typeof details.animate !== "function")) return
      event.preventDefault()
      setFaq(details, !(motion?.open ?? details.open))
    })
    details.addEventListener("focusin", event => {
      // If someone tabs to an answer link mid-opening, make it visible now.
      if (faqMotion.get(details)?.open && !summary.contains(event.target)) setFaq(details, true, false)
    })
  }
  const retarget = animate => {
    for (const details of rows) {
      const motion = faqMotion.get(details)
      if (motion) setFaq(details, motion.open, animate)
    }
  }
  onLanguageChange(() => retarget(false))
  addEventListener("resize", () => retarget(true))
  faqReduced.addEventListener?.("change", event => { if (event.matches) retarget(false) })
}

// Button groups support arrow keys without replacing the native buttons.
function bindChoices(buttons, select) {
  buttons.forEach((button, i) => {
    button.addEventListener("click", () => select(i))
    button.addEventListener("keydown", e => {
      const n = buttons.length
      const next = {ArrowRight: (i + 1) % n, ArrowLeft: (i + n - 1) % n, Home: 0, End: n - 1}[e.key]
      if (typeof next !== "number") return
      e.preventDefault()
      buttons[next].focus()
      select(next)
    })
  })
}

function initAgents() {
  const normalize = text => text.toLowerCase().replace(/[\s_-]+/g, "")
  const ranks = new Map(TOP.map((id, index) => [id, index]))
  function catalog() {
    const methods = {hooks: L("хуки", "hooks"), plugin: L("плагин", "plugin"), mcp: "MCP"}
    return Object.entries(agents()).flatMap(([kind, list]) => list.map(([id, name]) => ({
      id, name, method: methods[kind],
      rank: id === "custom" ? Infinity : (ranks.get(id) ?? TOP.length),
      terms: [id, name, kind, methods[kind]].map(normalize),
    }))).sort((a, b) => a.rank - b.rank)
  }
  let items = catalog()
  const count = items.filter(({id}) => id !== "custom").length
  for (const el of $$("[data-agents-count]")) el.textContent = count

  const grid = $("#ag-grid"), more = $("#ag-more"), query = $("#agent-query"), status = $("#agent-status")
  let open = false
  const limit = 6
  const render = () => {
    const q = normalize(query.value)
    const matches = q ? items.filter(a => a.terms.some(value => value.includes(q))) : items
    const visible = open || q ? matches : matches.slice(0, limit)
    grid.innerHTML = visible.map(({id, name, method}) =>
      `<li>${agentIcon(id, name)}<span>${esc(name)}</span><small>${method}</small></li>`
    ).join("")
    more.hidden = !!q || items.length <= limit
    more.setAttribute("aria-expanded", String(open))
    more.lastElementChild.textContent = open ? L("Свернуть", "Collapse") : L("Все интеграции", "All integrations")
    status.hidden = !q
    status.classList.toggle("sr-only", !!matches.length)
    status.textContent = matches.length ? L(`Найдено: ${matches.length}`, `Matches: ${matches.length}`) : L("Нет совпадений. ", "No matches. ")
    if (!matches.length) {
      const help = document.createElement("a")
      help.href = "#mcp-help"
      help.textContent = L("Как подключить агента через MCP", "How to connect via MCP")
      status.append(help)
    }
  }
  more.addEventListener("click", () => {
    open = !open
    render()
    if (open) {
      const firstNew = grid.children[limit]
      firstNew.tabIndex = -1
      firstNew.focus({preventScroll: true})
      firstNew.scrollIntoView({block: "nearest"})
    } else $("#agents").scrollIntoView({block: "start"})
  })
  onLanguageChange(() => {
    items = catalog()
    render()
  })
  query.addEventListener("input", render)
  query.addEventListener("keydown", e => {
    if (e.key !== "Escape" || !query.value) return
    e.preventDefault()
    query.value = ""
    render()
  })
  render()
}

// Transition only the changed readout, keeping controls and focus in place.
function cue(selector) {
  if (RM || matchMedia("(prefers-reduced-motion: reduce)").matches) return
  for (const el of $$(selector)) {
    el.animate?.([{ opacity: .4, transform: "translateY(5px)" }, { opacity: 1, transform: "none" }],
      { duration: 220, easing: "cubic-bezier(.2,.8,.2,1)" })
  }
}

// The prompt is decorative. Copy or select only the exact command shown.
function initInstall() {
  const buttons = $$(".os-tabs button"), command = $("[data-cmd]"), button = $("[data-copy]")
  let reset
  const sync = () => {
    for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.value === os))
    const win = os === "windows"
    $("#shell-name").textContent = win ? "PowerShell" : L("терминале", "your terminal")
    $("#install-source").href = win ? "/install.ps1" : "/install.sh"
    command.textContent = CMDS[os]
    $(".cmd .ps").textContent = win ? "PS>" : "$"
    button.classList.remove("done")
  }
  bindChoices(buttons, index => {
    const next = buttons[index].dataset.value
    if (os === next) return
    os = next
    sync()
    cue(".cmd code")
  })
  sync()
  onLanguageChange(sync)
  button.innerHTML = copyIcons()
  button.addEventListener("click", async () => {
    const text = command.textContent
    let copied = false
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
        copied = true
      } else {
        getSelection().selectAllChildren(command)
        copied = document.execCommand("copy")
        if (copied) getSelection().removeAllRanges()
      }
    } catch {}
    if (text !== command.textContent) return
    clearTimeout(reset)
    button.classList.toggle("done", copied)
    if (copied) {
      toast(L("Команда скопирована", "Command copied"))
      reset = setTimeout(() => button.classList.remove("done"), 1600)
    } else {
      getSelection().selectAllChildren(command)
      toast(L("Скопируй выделенную команду вручную", "Copy the selected command manually"), "warning")
    }
  })
}

// Explicitly labelled example data; the chart height, label and readout all
// use the same per-day value. The preview never reads private analytics.
const sampleWeek = () => [
  [L("Понедельник", "Monday"), L("Пн", "Mon"), 184, "claude-code", "Claude Code", 84720],
  [L("Вторник", "Tuesday"), L("Вт", "Tue"), 231, "opencode", "OpenCode", 151300],
  [L("Среда", "Wednesday"), L("Ср", "Wed"), 115, "gemini-cli", "Gemini CLI", 58400],
  [L("Четверг", "Thursday"), L("Чт", "Thu"), 278, "codex", "Codex CLI", 189600],
  [L("Пятница", "Friday"), L("Пт", "Fri"), 202, "claude-code", "Claude Code", 113100],
  [L("Суббота", "Saturday"), L("Сб", "Sat"), 82, "codex", "Codex CLI", 54300],
  [L("Воскресенье", "Sunday"), L("Вс", "Sun"), 0, "", "", 0],
]

function initPreview() {
  let week = sampleWeek()
  const days = $("#days"), metrics = $(".metric-tabs")
  const tabs = $$("button", metrics)
  days.innerHTML = week.map(([, short], index) =>
    `<button type="button">
      <span class="track" aria-hidden="true"><span class="bar" style="--lag:${index*18}ms"></span></span>
      <span>${short}</span>
    </button>`
  ).join("")
  const buttons = $$("button", days)
  let selected = 3, metric
  function renderDay() {
    const [name, , minutes, id, agent, tokens] = week[selected]
    const time = durText(minutes * 60), count = tokens.toLocaleString(LOCALE)
    buttons.forEach((button, i) => {
      button.setAttribute("aria-pressed", String(i === selected))
      button.tabIndex = i === selected ? 0 : -1
    })
    $("#duration").textContent = metric === "time" ? time : count
    $("#weekday").textContent = name
    $("#day-agent").innerHTML = agent
      ? `<span class="sr-only">${L("Ведущий агент: ", "Top agent: ")}</span>${agentIcon(id,agent)}${esc(agent)}`
      : L("Нет активности", "No activity")
    $("#day-tokens").textContent = metric === "time" ? count + L(" токенов", " tokens") : time
  }
  function renderMetric(next) {
    metric = next
    metrics.dataset.active = next
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.metric === next))
    const column = next === "time" ? 2 : 5
    const peak = Math.max(...week.map(day => day[column]))
    buttons.forEach((button, i) => {
      const day = week[i], value = day[column]
      const label = next === "time" ? durText(value * 60) : value.toLocaleString(LOCALE) + L(" токенов", " tokens")
      button.setAttribute("aria-label", day[0] + ", " + label)
      $(".bar", button).style.height = value / peak * 100 + "%"
    })
    renderDay()
  }
  bindChoices(buttons, i => {
    if (i === selected) return
    selected = i
    renderDay()
    cue("#preview .readout, #preview .day-detail")
  })
  bindChoices(tabs, i => {
    if (tabs[i].dataset.metric === metric) return
    renderMetric(tabs[i].dataset.metric)
    cue("#duration, #day-tokens")
  })
  onLanguageChange(() => {
    week = sampleWeek()
    buttons.forEach((button, i) => { button.lastElementChild.textContent = week[i][1] })
    renderMetric(metric)
  })
  renderMetric("time")
}

async function initVersion() {
  try {
    const j = await (await fetch("/api/v1/client")).json()
    if (j.version) $("#version").textContent = "v" + j.version
  } catch {}
}

hydrate()
for (const el of $$("[data-brand]")) el.innerHTML = brand(el.dataset.brand)
initMenu()
initFaq()
initTheme()
initNav()
initPreview()
initInstall()
initAgents()
initTooltips()
initVersion()
