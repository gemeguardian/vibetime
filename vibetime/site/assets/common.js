// Shared helpers for the vibetime site: theme, icons, formatting, motion, clipboard, tooltip.
import { UI, brandData } from "./icons.js"
import { EN, LOCALE, initLang, onLanguageChange, pw, t } from "./i18n.js"
export { EN, LANG, LOCALE, applyLang, onLanguageChange, pw, t } from "./i18n.js"

export const $ = (sel, root = document) => root.querySelector(sel)
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)]
export const RM = matchMedia("(prefers-reduced-motion: reduce)").matches

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c])
}

/* ------------------------------------------------------------------ icons */
/** Material Symbols Rounded icon. */
export function icon(name, cls = "") {
  const body = UI[name] || ""
  return `<svg class="i ${cls}" viewBox="0 -960 960 960" aria-hidden="true">${body}</svg>`
}
export function brand(key, cls = "") {
  const d = brandData(key)
  if (!d) return ""
  return `<svg class="bi ${cls}" viewBox="${d[0]}"${d[2] ? ' fill-rule="evenodd"' : ""} aria-hidden="true">${d[1]}</svg>`
}
function letter(name) {
  const w = String(name || "?").replace(/[^\p{L}\p{N} ]/gu, " ").trim()
  return `<span class="mono-letter">${esc((w[0] || "?").toUpperCase())}</span>`
}
/** Private agents from the server's agents folder: id -> {name, icon: {viewBox, body}} */
const CUSTOM = {}
export function registerAgents(list) {
  for (const a of list || []) CUSTOM[a.id] = a
}
function customIcon(id) {
  const ic = CUSTOM[id]?.icon
  return ic ? `<svg class="bi" viewBox="${esc(ic.viewBox)}" aria-hidden="true">${ic.body}</svg>` : ""
}
/** Square tile with the agent's logo (or its first letter). */
export function agentIcon(id, label, cls = "") {
  const tone = id === "claude-code" ? "agent-claude" : id === "codex" ? "agent-codex" : ""
  return `<span class="ico ${cls}">${customIcon(id) || brand(id, tone) || letter(label || CUSTOM[id]?.name || id)}</span>`
}
const MODEL_VENDORS = [
  [/claude|opus|sonnet|haiku/, "m:claude"], [/gpt|o[134]-|codex|openai/, "m:openai"], [/gemini|gemma/, "m:gemini"],
  [/deepseek/, "m:deepseek"], [/qwen|qwq/, "m:qwen"], [/kimi|moonshot/, "m:kimi"], [/glm|zhipu|chatglm/, "m:glm"],
  [/grok/, "m:grok"], [/mistral|devstral|codestral|magistral/, "m:mistral"], [/llama/, "m:meta"], [/minimax/, "m:minimax"],
  [/gitlab|duo/, "m:gitlab"],
]
export function modelIcon(name) {
  if (!name || name === "Unknown") return `<span class="ico unknown">${icon("unknown")}</span>`
  const n = String(name || "").toLowerCase()
  const hit = MODEL_VENDORS.find(([re]) => re.test(n))
  return `<span class="ico">${(hit && brand(hit[1])) || letter(name)}</span>`
}
export function langIcon(name) {
  return `<span class="ico">${brand("l:" + name) || letter(name)}</span>`
}

export const LOGO = `<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="6" fill="var(--md-primary)"/><path d="M5 9.5h5.9l5.3 11.3 4.1-8.7h5.8L19.4 26H13zM21.4 9.5l1.8-3.7H29l-1.8 3.7z" fill="var(--md-on-primary)"/></svg>`

/** Replaces <span data-i="name"> placeholders with icons (other elements get the icon prepended)
 *  and inlines the logo into [data-logo]. */
export function hydrate(root = document) {
  for (const el of $$("[data-i]", root)) {
    const name = el.dataset.i
    el.removeAttribute("data-i")
    if (el.tagName === "SPAN" && !el.childNodes.length) {
      const t = document.createElement("template")
      t.innerHTML = icon(name, el.className)
      el.replaceWith(t.content)
    } else el.insertAdjacentHTML("afterbegin", icon(name))
  }
  for (const el of $$("[data-logo]", root)) {
    el.removeAttribute("data-logo")
    el.innerHTML = LOGO
  }
}

onLanguageChange(() => hydrate())

/* ------------------------------------------------------------------ theme */
const THEMES = ["auto", "dark", "light"]
const THEME_ICON = { auto: "monitor", dark: "moon", light: "sun" }
const themeLabels = () => EN
  ? { auto: "Theme: system", dark: "Theme: dark", light: "Theme: light" }
  : { auto: "Тема: как в системе", dark: "Тема: тёмная", light: "Тема: светлая" }
export function initTheme() {
  initLang()
  let pref = localStorage.getItem("vt-theme") || "auto"
  if (!THEMES.includes(pref)) pref = "auto"
  const mq = matchMedia("(prefers-color-scheme: light)")
  const syncButtons = () => {
    const label = themeLabels()[pref]
    for (const b of $$("[data-theme-toggle]")) {
      b.innerHTML = icon(THEME_ICON[pref])
      b.setAttribute("aria-label", label)
      b.dataset.tip = label
    }
  }
  onLanguageChange(syncButtons)
  const apply = () => {
    document.documentElement.dataset.theme = pref === "auto" ? (mq.matches ? "light" : "dark") : pref
    syncButtons()
    document.dispatchEvent(new Event("vt-theme"))
  }
  mq.addEventListener("change", () => pref === "auto" && apply())
  for (const b of $$("[data-theme-toggle]")) {
    b.addEventListener("click", () => {
      pref = THEMES[(THEMES.indexOf(pref) + 1) % THEMES.length]
      localStorage.setItem("vt-theme", pref)
      const go = () => apply()
      document.startViewTransition && !RM ? document.startViewTransition(go) : go()
    })
  }
  apply()
}

export function initNav() {
  const nav = $(".nav")
  if (!nav) return
  const on = () => nav.classList.toggle("scrolled", scrollY > 8)
  addEventListener("scroll", on, { passive: true })
  on()
}

/* ------------------------------------------------------------------ formatting */
export function hm(sec) {
  sec = Math.max(0, Math.round(sec || 0))
  return { h: Math.floor(sec / 3600), m: Math.floor((sec % 3600) / 60) }
}
export function durText(sec) {
  const { h, m } = hm(sec)
  const H = t("ч", "h"), M = t("мин", "min")
  if (h && m) return `${h} ${H} ${m} ${M}`
  if (h) return `${h} ${H}`
  if (m) return `${m} ${M}`
  return sec > 0 ? `< 1 ${M}` : `0 ${M}`
}
export function durShort(sec) {
  const { h, m } = hm(sec)
  const H = t("ч", "h"), M = t("м", "m")
  if (h >= 100) return `${h.toLocaleString(LOCALE)} ${H}`
  if (h) return m ? `${h} ${H} ${m} ${M}` : `${h} ${H}`
  return m || !(sec > 0) ? `${m} ${M}` : `<1 ${M}`
}
export const modelName = (x) => (x.name === "Unknown" ? t("Не указана", "Not reported") : x.label || x.name)
/** Tooltip for a breakdown row; a model family also lists its variants with their time. */
export function itemTip(x, name) {
  let tip = `<b>${esc(durText(x.total_seconds))}</b><span>${esc(name)} \u00b7 ${Math.round(x.percent * 10) / 10}%</span>`
  const v = x.variants || []
  if (v.length > 1 || (v.length === 1 && v[0].name !== name && v[0].name !== x.name)) {
    tip += `<div class="tv">${v.map((y) => `<p><span>${esc(y.name)}</span><em>${esc(durText(y.total_seconds))}</em></p>`).join("")}</div>`
  }
  return esc(tip)
}
/** "31ч 24м" with muted unit letters, for big numbers. */
export function durHTML(sec) {
  const { h, m } = hm(sec)
  const u = (s) => `<span class="u">${s}</span>`
  const H = t("ч", "h"), M = t("м", "m")
  if (!h) return `${m}${u(M)}`
  if (h >= 100) return `${h.toLocaleString(LOCALE)}${u(H)}`
  return `${h}${u(H)} ${m}${u(M)}`
}
export function compact(n) {
  n = Number(n || 0)
  const a = Math.abs(n)
  const f = (v, d) => (EN ? v.toFixed(d).replace(/\.0$/, "") : v.toFixed(d).replace(/\.0$/, "").replace(".", ","))
  if (a >= 1e9) return f(n / 1e9, a >= 1e10 ? 0 : 1) + t(" млрд", "B")
  if (a >= 1e6) return f(n / 1e6, a >= 1e7 ? 0 : 1) + t(" млн", "M")
  if (a >= 1e4) return Math.round(n / 1e3) + t(" тыс", "K")
  return Math.round(n).toLocaleString(LOCALE)
}
const EN_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
let MONTHS
export let MONTHS_SHORT, WEEKDAYS
function dateLabels() {
  MONTHS = EN ? EN_MONTHS : ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
  MONTHS_SHORT = EN ? EN_MONTHS : ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
  WEEKDAYS = EN ? ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] : ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
}
dateLabels()
onLanguageChange(dateLabels)

export function dayLabel(iso) {
  const [, m, d] = iso.split("-").map(Number)
  return EN ? `${MONTHS[m - 1]} ${d}` : `${d} ${MONTHS[m - 1]}`
}
export function parseDay(iso) {
  const [y, m, d] = iso.split("-").map(Number)
  return new Date(y, m - 1, d)
}
export function isoDay(dt) {
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`
}
export function ago(iso) {
  if (!iso) return ""
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 90) return t("только что", "just now")
  if (s < 3600) return t(`${Math.round(s / 60)} мин назад`, `${Math.round(s / 60)} min ago`)
  if (s < 86400) return t(`${Math.round(s / 3600)} ч назад`, `${Math.round(s / 3600)} h ago`)
  const d = Math.round(s / 86400)
  return d === 1 ? t("вчера", "yesterday") : `${d} ${pw(d, ["день", "дня", "дней"], ["day", "days"])} ${t("назад", "ago")}`
}

/* ------------------------------------------------------------------ motion */
const lastValues = new Map()
/** Animates el's content from its previous value (by key) to `to`. */
export function countUp(el, to, fmt = (v) => Math.round(v).toLocaleString(LOCALE), ms = 1200, key = el?.id) {
  if (!el) return
  const from = lastValues.has(key) ? lastValues.get(key) : 0
  lastValues.set(key, to)
  if (RM || from === to) return void (el.innerHTML = fmt(to))
  const t0 = performance.now()
  const step = (t) => {
    const p = Math.min(1, (t - t0) / ms)
    const e = 1 - Math.pow(1 - p, 4)
    el.innerHTML = fmt(from + (to - from) * e)
    if (p < 1) requestAnimationFrame(step)
  }
  requestAnimationFrame(step)
}

/** Sets a counted value without animation (live ticking); the next countUp starts from it. */
export function setCount(el, v, fmt, key = el?.id) {
  if (!el) return
  lastValues.set(key, v)
  const html = fmt(v)
  if (el._vt !== html) el.innerHTML = el._vt = html
}

/* ------------------------------------------------------------------ shared report panels */
export const num = (n) => Math.round(n || 0).toLocaleString(LOCALE)
export const tokensOf = (t = {}) => (t.input || 0) + (t.output || 0) + (t.reasoning || 0) + (t.cache_read || 0) + (t.cache_write || 0)

/** Breakdown rows: the tinted background is the share of the top item. */
export function rows(items, iconFn, nameFn = (x) => x.name, filter = "") {
  if (!items?.length) return `<div class="empty">${icon("layers")}<span>${t("Ничего за этот период", "Nothing for this period")}</span></div>`
  const max = Math.max(...items.map((x) => x.total_seconds), 1)
  return `<div class="rows">${items.map((x, i) => {
    const name = nameFn(x)
    const action = filter && x.name && !["Unknown", "Other"].includes(x.name) && !x.name.includes(",")
    const tag = action ? "button" : "div"
    const drill = action ? ` type="button" data-filter="${filter}" data-key="${esc(x.name)}" data-label="${esc(name)}" aria-label="${esc(name)} · ${esc(durText(x.total_seconds))} · ${t("Открыть сессии", "View sessions")}"` : ""
    return `<${tag} class="rw"${drill} style="--w:${((x.total_seconds / max) * 100).toFixed(2)}%;--d:${i * 40}ms" data-tip="${itemTip(x, name)}">
      ${iconFn(x)}<span class="nm">${esc(name)}</span><span class="bar"><i></i></span><span class="v">${esc(durShort(x.total_seconds))}</span><span class="pc">${Math.round(x.percent)}%</span>
    </${tag}>`
  }).join("")}</div>`
}

export function workPanel(summary, { showSessions = false } = {}) {
  const ACT = { generating: t("Генерация", "Generation"), tools: t("Инструменты", "Tools"), prompting: t("Промпты", "Prompts"), other: t("Другое", "Other") }
  const T = summary.totals || {}
  // "other" (window activity without prompts, generation or tool calls) only when it is worth a minute
  const acts = (summary.activity || []).filter((a) => a.total_seconds >= (a.name === "other" ? 60 : 1))
  const order = ["generating", "tools", "prompting", "other"]
  acts.sort((a, b) => order.indexOf(a.name) - order.indexOf(b.name))
  const cls = (n) => "s" + (order.indexOf(n) + 1 || 4)
  const html = acts.length
    ? `<div class="split">${acts.map((a, i) => `<i class="${cls(a.name)}" style="flex:${a.total_seconds};--d:${i * 90}ms" data-tip="<b>${durText(a.total_seconds)}</b><span>${ACT[a.name] || esc(a.name)}</span>"></i>`).join("")}</div>
      <div class="kv">${acts.map((a) => `<div class="r"><span class="n"><i class="${cls(a.name)}"></i>${ACT[a.name] || esc(a.name)}</span><span class="vv">${durShort(a.total_seconds)}</span><span class="p">${Math.round(a.percent)}%</span></div>`).join("")}</div>`
    : ""
  const facts = [
    [t("Промпты", "Prompts"), num(T.prompts)],
    [t("Вызовы инструментов", "Tool calls"), num(T.tool_calls)],
  ]
  if (showSessions) facts.push([t("Сессии", "Sessions"), num(summary.sessions_count)])
  else if (tokensOf(T.tokens)) facts.push([t("Токены", "Tokens"), compact(tokensOf(T.tokens))])
  if (T.lines_added || T.lines_removed) facts.push([t("Строки кода", "Lines of code"), `<span class="add">+${num(T.lines_added)}</span><span class="del">−${num(T.lines_removed)}</span>`])
  return html + `<div class="kv kv2 facts">${facts.map(([k, v]) => `<div class="r"><span class="n">${k}</span><span class="vv">${v}</span></div>`).join("")}</div>`
}

/** Sliding indicator for .tabs; returns a function to re-sync after changes. */
export function tabs(box, onChange) {
  let ind = $(".ind", box)
  if (!ind) box.prepend((ind = Object.assign(document.createElement("span"), { className: "ind" })))
  const sync = (instant) => {
    const on = $('button[aria-selected="true"]', box)
    if (!on) return
    if (instant) ind.style.transition = "none"
    ind.style.width = on.offsetWidth + "px"
    ind.style.transform = `translateX(${on.offsetLeft - 3}px)`
    if (instant) requestAnimationFrame(() => (ind.style.transition = ""))
  }
  box.addEventListener("click", (e) => {
    const b = e.target.closest("button")
    if (!b || b.getAttribute("aria-selected") === "true") return
    for (const x of $$("button", box)) x.setAttribute("aria-selected", x === b)
    sync()
    onChange?.(b.dataset.value, b)
  })
  addEventListener("resize", () => sync(true))
  document.fonts?.ready.then(() => sync(true))
  // labels change width when the web font swaps in (or the language changes): keep the indicator on its tab
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => sync(true))
    for (const b of $$("button", box)) ro.observe(b)
  }
  sync(true)
  return sync
}

/* ------------------------------------------------------------------ tooltip */
export function initTooltips(root = document) {
  const tip = Object.assign(document.createElement("div"), { className: "tip", role: "tooltip" })
  document.body.append(tip)
  let cur = null, pinned = false
  const put = (x, y) => {
    const r = tip.getBoundingClientRect()
    tip.style.left = Math.max(8, Math.min(x, innerWidth - r.width - 8)) + "px"
    tip.style.top = Math.max(8, y) + "px"
  }
  const place = (e) => {
    const pad = 14, r = tip.getBoundingClientRect()
    let x = e.clientX + pad, y = e.clientY + pad
    if (x + r.width > innerWidth - 8) x = e.clientX - r.width - pad
    if (y + r.height > innerHeight - 8) y = e.clientY - r.height - pad
    put(x, y)
  }
  const show = (t) => {
    cur = t
    tip.innerHTML = t.dataset.tip
    tip.classList.add("show")
  }
  const hide = () => {
    cur = null
    pinned = false
    tip.classList.remove("show")
  }
  onLanguageChange(hide)
  root.addEventListener("pointerover", (e) => {
    const t = e.target.closest?.("[data-tip]")
    if (!t || e.pointerType === "touch") return
    show(t)
    pinned = false
    place(e)
  })
  root.addEventListener("pointermove", (e) => cur && !pinned && place(e), { passive: true })
  root.addEventListener("pointerout", (e) => {
    if (cur && !pinned && !cur.contains(e.relatedTarget)) hide()
  })
  // hints with tabindex also open on keyboard focus and on tap (touch screens have no hover)
  root.addEventListener("focusin", (e) => {
    const t = e.target.closest?.("[data-tip][tabindex]")
    if (!t) return
    show(t)
    pinned = true
    const a = t.getBoundingClientRect(), r = tip.getBoundingClientRect()
    put(a.right - r.width, a.bottom + r.height + 16 > innerHeight ? a.top - r.height - 8 : a.bottom + 8)
  })
  root.addEventListener("focusout", (e) => pinned && cur === e.target && hide())
  addEventListener("scroll", () => pinned && hide(), { passive: true })
}

/* ------------------------------------------------------------------ toast / clipboard */
let toastEl, toastT
export function toast(text, ic = "check") {
  if (!toastEl) document.body.append((toastEl = Object.assign(document.createElement("div"), { className: "toast", role: "status" })))
  toastEl.innerHTML = icon(ic) + esc(text)
  requestAnimationFrame(() => toastEl.classList.add("show"))
  clearTimeout(toastT)
  toastT = setTimeout(() => toastEl.classList.remove("show"), 2200)
}
export async function copy(text, btn) {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const ta = Object.assign(document.createElement("textarea"), { value: text })
    ta.style.cssText = "position:fixed;opacity:0"
    document.body.append(ta)
    ta.select()
    document.execCommand("copy")
    ta.remove()
  }
  if (btn) {
    btn.classList.add("done")
    setTimeout(() => btn.classList.remove("done"), 1600)
  }
}
export const copyIcons = () => icon("copy", "cp") + icon("check", "ok")

/* ------------------------------------------------------------------ ripple (state layer press) */
const RIPPLE_HOSTS = ".btn, .tabs button, .kpi.click"
export function initRipple(root = document) {
  root.addEventListener("pointerdown", (e) => {
    const t = e.target.closest?.(RIPPLE_HOSTS)
    if (!t || RM || e.button > 0) return
    const r = t.getBoundingClientRect(), d = Math.hypot(r.width, r.height) * 2
    const s = document.createElement("span")
    s.className = "ripple"
    s.style.cssText = `width:${d}px;height:${d}px;left:${e.clientX - r.left - d / 2}px;top:${e.clientY - r.top - d / 2}px`
    t.append(s)
    const t0 = performance.now()
    const end = () => {
      removeEventListener("pointerup", end)
      removeEventListener("pointercancel", end)
      setTimeout(() => { s.classList.add("out"); setTimeout(() => s.remove(), 500) }, Math.max(0, 260 - (performance.now() - t0)))
    }
    addEventListener("pointerup", end)
    addEventListener("pointercancel", end)
  })
}
