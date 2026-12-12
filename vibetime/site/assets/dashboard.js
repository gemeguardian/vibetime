// vibetime — personal dashboard
import {
  $, $$, RM, esc, icon, agentIcon, modelIcon, langIcon, initTheme, initNav, hydrate, durText, durShort, durHTML, modelName,
  compact, registerAgents, MONTHS_SHORT, WEEKDAYS, dayLabel, parseDay, isoDay, ago, countUp, setCount, tabs, initTooltips, toast,
  initRipple, rows, workPanel, tokensOf, num,
} from "./common.js"
import { authConfig, avatar, clearLegacyKey, toLogin } from "./auth.js"
import { LANG, LOCALE, pw, t as L, onLanguageChange } from "./i18n.js"

const DAYS_RU = ["день", "дня", "дней"]
const PROMPTS_RU = ["промпт", "промпта", "промптов"]

const RANGES = ["today", "last_7_days", "last_30_days", "last_year", "all_time"]
const REFRESH_MS = 120_000
const share = (f) => (f * 100).toLocaleString(LOCALE, { minimumFractionDigits: f < 0.1 ? 1 : 0, maximumFractionDigits: f < 0.1 ? 1 : 0 }) + "%"

const app = $("#app")
let range = RANGES.includes(localStorage.getItem("vt-range")) ? localStorage.getItem("vt-range") : "last_7_days"
const qRange = new URLSearchParams(location.search).get("range")
if (RANGES.includes(qRange)) range = qRange
let goalH = Math.min(10, Math.max(2, Math.round(Number(localStorage.getItem("vt-goal"))) || 6))
let UM, UH, PER, PREV, VIEWS
function dashboardLabels() {
  UM = L("м", "m")
  UH = L("ч", "h")
  PER = { today: L("сегодня", "today"), last_7_days: L("за неделю", "last 7 days"), last_30_days: L("за 30 дней", "last 30 days"), last_year: L("за год", "last year"), all_time: L("за всё время", "all time") }
  PREV = { today: L("ко вчера", "vs yesterday"), last_7_days: L("к прошлой неделе", "vs last week"), last_30_days: L("к прошлым 30 дням", "vs previous 30 days"), last_year: L("к прошлому году", "vs last year") }
  VIEWS = { overview: L("Обзор", "Overview"), breakdown: L("Аналитика", "Insights"), sessions: L("Сессии", "Sessions") }
}
dashboardLabels()

const readView = () => {
  const v = new URLSearchParams(location.search).get("view")
  return Object.hasOwn(VIEWS, v) ? v : "overview"
}
let view = readView()
let timer = 0, request = null, last = null, syncTabs = null
const PAGE_SIZE = 10
const goalDialog = $("#goal-dialog")
const message = $("#dash-message")
const motionAllowed = () => !RM && !matchMedia("(prefers-reduced-motion: reduce)").matches
function animateSwap(el) {
  el.classList.remove("swap")
  if (!motionAllowed()) return
  void el.offsetWidth
  el.classList.add("swap")
}

/* ------------------------------------------------------------------ live
 * The server counts the pause after the latest event of a session the AI is busy in (live_from_ms)
 * up to "now" while it is within its limit, and says until when that holds (live_until_ms). Between
 * refreshes the page keeps counting exactly like the server would; if live_until_ms passes without
 * new events (or your next prompt comes first) the pause was not AI work: the page refetches and the
 * pause is dropped. */
const sinceFetch = (d) => Date.now() - d.at
const liveExtra = (x, d) => (x?.live_until_ms ? Math.max(0, Math.min(sinceFetch(d), x.live_until_ms - x.as_of_ms)) / 1000 : 0)
const isLive = (d) => !!d.today?.live_until_ms && sinceFetch(d) < d.today.live_until_ms - d.today.as_of_ms
const expired = (d) => [d.today, d.s].some((x) => x?.live_until_ms && sinceFetch(d) >= x.live_until_ms - x.as_of_ms)
/** Whole minutes since the latest event while the pause still counts. */
const pauseMin = (d) => (isLive(d) && d.today.live_from_ms ? Math.floor((d.today.as_of_ms + sinceFetch(d) - d.today.live_from_ms) / 60e3) : 0)
const todayNow = (d) => (d.today.total_seconds || 0) + liveExtra(d.today, d)
let renderedAt = 0, tickKey = ""

/* ------------------------------------------------------------------ api */
async function api(path, signal) {
  const r = await fetch("/api/v1/" + path, { credentials: "same-origin", signal })
  if (r.status === 401) throw Object.assign(new Error(L("Нужно войти", "Sign-in required")), { auth: true })
  if (!r.ok) throw new Error(L(`Сервер ответил ${r.status}`, `Server returned ${r.status}`))
  return r.json()
}
const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n)

// everything in parallel; only the previous-period query waits for the range bounds
async function fetchAll(r, signal) {
  const get = (p) => api(p, signal)
  const main = get(`stats/${r}?lang=${LANG}&limit=8`)
  const prev = r === "all_time" ? Promise.resolve(null) : main.then((s) => {
    const start = parseDay(s.start), days = s.days || 1
    return get(`stats?start=${isoDay(addDays(start, -days))}&end=${isoDay(addDays(start, -1))}&limit=1`)
  }).catch(() => null)
  const [s, today, p, streaks, cal, hours, sums, ses, timeline] = await Promise.all([
    main,
    r === "today" ? main : get(`stats/today?lang=${LANG}&limit=1`),
    prev,
    get("streaks"),
    get("calendar"),
    get(`insights/hours?range=${r}`),
    hasWeek(r) ? get(`summaries?range=${r}&limit=1`) : null,
    get(`sessions?limit=${PAGE_SIZE}&sort=recent&range=${r}`),
    hasWeek(r) ? api("durations?range=last_7_days&merge_gap=0", globalThis.AbortSignal?.any && AbortSignal.timeout ? AbortSignal.any([signal, AbortSignal.timeout(5000)]) : signal)
      .then(weekBins).catch(() => null) : null,
  ])
  const at = Date.now()
  // Only the week needs project/agent labels. For longer ranges use the
  // calendar's matching daily totals; /summaries caps history at 1,100 days.
  let days = sums?.data
  if (!days && r !== "today") {
    days = cal.data.filter(day => day.date >= s.start && day.date <= s.end)
    if (s.timezone !== cal.timezone || s.end > cal.end) {
      // Midnight / a timezone change landed between the parallel requests.
      days = (await get(`calendar?range=${r}`)).data
    } else if (s.start < cal.start) {
      // Fetch just the missing tail, not another copy of the last year.
      const end = isoDay(addDays(parseDay(cal.start), -1))
      const older = await get(`calendar?start=${s.start}&end=${end}`)
      days = older.data.concat(days)
    }
  }
  return { r, s, today, prev: p, streaks, cal, hours, days, ses, prints: dayprintData(timeline, sums), at }
}
const cache = new Map()   // range -> last data: switching back renders instantly, then refreshes quietly

/* ------------------------------------------------------------------ gate */
function gate() {
  clearInterval(timer)
  toLogin("/dashboard" + location.search)
}

/* ------------------------------------------------------------------ Dashboard loader */
// Every shape is sampled as N radii on the same angle grid, so any two shapes morph into each other
// by simple interpolation.
const N = 96
const TAU = Math.PI * 2
const polar = (f) => Array.from({ length: N }, (_, i) => f((i / N) * TAU))
const roundBox = (x, y, w, h, r) => {
  const qx = Math.abs(x) - w + r, qy = Math.abs(y) - h + r
  return Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - r
}
function polySd(V, x, y) {
  let d = Infinity, inside = true
  for (let i = 0; i < V.length; i++) {
    const [ax, ay] = V[i], [bx, by] = V[(i + 1) % V.length]
    const ex = bx - ax, ey = by - ay, px = x - ax, py = y - ay
    const t = Math.max(0, Math.min(1, (px * ex + py * ey) / (ex * ex + ey * ey)))
    d = Math.min(d, Math.hypot(px - ex * t, py - ey * t))
    if (ex * py - ey * px < 0) inside = false
  }
  return inside ? -d : d
}
const sdfShape = (sdf) => polar((t) => {
  const dx = Math.cos(t), dy = Math.sin(t)
  let lo = 0, hi = 2
  for (let k = 0; k < 22; k++) { const m = (lo + hi) / 2; sdf(dx * m, dy * m) > 0 ? (hi = m) : (lo = m) }
  return lo
})
const rpoly = (n, rho, rot = -Math.PI / 2) => {
  const V = Array.from({ length: n }, (_, i) => [Math.cos(rot + (i * TAU) / n) * (1 - rho), Math.sin(rot + (i * TAU) / n) * (1 - rho)])
  return sdfShape((x, y) => polySd(V, x, y) - rho)
}
const wave = (n, a, p = 1, ph = 0) => polar((t) => { const c = Math.cos(n * t + ph); return 1 + a * Math.sign(c) * Math.abs(c) ** p })
const norm = (r) => { const m = Math.max(...r); return r.map((v) => v / m) }

const SHAPES = Object.fromEntries(Object.entries({
  pill: sdfShape((x, y) => roundBox(x, y, 1, 0.58, 0.58)),
  oval: polar((t) => 1 / Math.hypot(Math.cos(t), Math.sin(t) / 0.72)),
  pentagon: rpoly(5, 0.24),
  cookie4: wave(4, 0.1, 1, Math.PI / 4 * 4),
  cookie9: wave(9, 0.06),
  sunny: wave(8, 0.11, 0.85),
  softburst: wave(10, 0.1, 0.9),
}).map(([k, v]) => [k, norm(v)]))

const fx = (v) => Math.round(v * 10) / 10
/** Smooth closed SVG path (Catmull-Rom) for radii r in a s×s box, rotated by rot radians. */
function shapePath(r, rot = 0, s = 100) {
  const h = s / 2
  const P = r.map((v, i) => { const t = (i / N) * TAU + rot; return [h + h * v * Math.cos(t), h + h * v * Math.sin(t)] })
  let d = `M${fx(P[0][0])} ${fx(P[0][1])}`
  for (let i = 0; i < N; i++) {
    const p0 = P[(i - 1 + N) % N], p1 = P[i], p2 = P[(i + 1) % N], p3 = P[(i + 2) % N]
    d += `C${fx(p1[0] + (p2[0] - p0[0]) / 6)} ${fx(p1[1] + (p2[1] - p0[1]) / 6)} ${fx(p2[0] - (p3[0] - p1[0]) / 6)} ${fx(p2[1] - (p3[1] - p1[1]) / 6)} ${fx(p2[0])} ${fx(p2[1])}`
  }
  return d + "Z"
}
const mix = (a, b, p) => a.map((v, i) => v + (b[i] - v) * p)
/** Damped spring 0 -> 1 with a little overshoot (M3 Expressive "spatial" feel). */
const spring = (x) => (x >= 1 ? 1 : 1 - Math.exp(-6.5 * x) * Math.cos(9.5 * x))

const LOADER_SEQ = ["softburst", "cookie9", "pentagon", "pill", "sunny", "cookie4", "oval"]
function startLoader(path) {
  let i = 0, start = performance.now()
  const shape = index => SHAPES[LOADER_SEQ[index % LOADER_SEQ.length]]
  path.setAttribute("d", shapePath(shape(0)))
  if (RM) return
  function step(now) {
    if (!path.isConnected) return
    const progress = Math.min(1, Math.max(0, (now - start) / 650))
    const p = spring(progress)
    path.setAttribute("d", shapePath(mix(shape(i), shape(i + 1), p), (i + p) * Math.PI / 2))
    if (progress < 1) requestAnimationFrame(step)
    else {
      i++
      setTimeout(() => { start = performance.now(); requestAnimationFrame(step) }, 80)
    }
  }
  requestAnimationFrame(step)
}

/* ------------------------------------------------------------------ skeleton */
function skeleton() {
  app.innerHTML = `
    <div class="dh"><div class="sk-line" style="width:min(220px,50vw);margin-bottom:18px"></div><div class="sk-line" style="height:60px;width:min(380px,75vw)"></div></div>
    <div class="sk" style="height:130px"></div>
    <div class="sk-load"><span class="loader contained lg" role="progressbar" aria-label="${L("Загрузка", "Loading")}"><svg viewBox="0 0 100 100" aria-hidden="true"><path/></svg></span></div>`
  startLoader($(".loader path", app))
}

/* --------------------------------------------------------- Dayprint / 7 days
 * Durations are unsliced, with merge_gap=0. Union again before splitting at
 * quarter-hours, so concurrent agents can never paint the same moment twice.
 * Use wall time in the account timezone, not the browser's. On a fall-back
 * day repeated quarters share a mark; retain both durations in the tooltip.
 */
const QUARTER = 15 * 60_000
const clockHour = (h) => String(h).padStart(2, "0")
const hasWeek = (r) => r === "last_7_days"
let inspectedDay = null

function weekBins(blocks) {
  if (!Array.isArray(blocks?.data) || blocks.days !== 7 || !blocks.timezone) return null
  const { start_ms: lo, end_ms: hi } = blocks
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo || hi - lo > 8 * 86400_000) return null
  const clock = new Intl.DateTimeFormat("en-GB", {
    timeZone: blocks.timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hourCycle: "h23", hour: "2-digit", minute: "2-digit",
  })
  const week = new Map()
  const sorted = blocks.data.slice().sort((a, b) => a.start_ms - b.start_ms)
  let covered = lo
  for (const { start_ms, end_ms } of sorted) {
    if (!Number.isFinite(start_ms) || !Number.isFinite(end_ms) || end_ms < start_ms) return null
    const end = Math.min(hi, end_ms)
    for (let t = Math.max(covered, start_ms); t < end;) {
      // The past seven days have UTC offsets aligned to 15 min in current IANA zones.
      const next = Math.min(end, (Math.floor(t / QUARTER) + 1) * QUARTER)
      const z = Object.fromEntries(clock.formatToParts(t).map(({ type, value }) => [type, value]))
      const key = z.year + "-" + z.month + "-" + z.day
      if (!week.has(key)) week.set(key, new Float64Array(96))
      week.get(key)[Number(z.hour) * 4 + Math.floor(z.minute / 15)] += (next - t) / 1000
      t = next
    }
    covered = Math.max(covered, end)
  }
  return { week, timezone: blocks.timezone, start: blocks.start, end: blocks.end }
}

// The summary endpoint remains the source of truth for totals. If the optional
// timeline is missing or spans a different week, fall back to daily totals.
function dayprintData(timeline, sums) {
  if (!timeline || timeline.timezone !== sums.timezone || timeline.start !== sums.start ||
      timeline.end !== sums.end || sums.data?.length !== 7) return null
  return sums.data.map(({ date, total_seconds, projects, agents }) => {
    const slots = timeline.week.get(date) || new Float64Array(96)
    const hours = Array.from({ length: 24 }, (_, h) => {
      const q = h * 4
      return slots[q] + slots[q + 1] + slots[q + 2] + slots[q + 3]
    })
    const known = slots.some((v) => v > 0) || !total_seconds
    const mixed = [projects?.[0], agents?.[0]].some(item => item && item.total_seconds < total_seconds)
    return { date, total_seconds, hours, slots, known, mixed, project: projects?.[0]?.name, agent: agents?.[0]?.name }
  })
}

function printTime(d, day) {
  const sec = day.date === d.today.end ? todayNow(d) : day.total_seconds
  return sec > 0 && sec < 60 ? esc(durShort(sec)) : durHTML(sec)
}

// Show the selected day's quarter-hours on a separate track, never behind text.
function dayDetail(d, day) {
  const { date, slots, hours, known } = day
  const peak = hours.indexOf(Math.max(...hours))
  const headline = date === d.today.end ? L("Сегодня", "Today") : WEEKDAYS[(parseDay(date).getDay() + 6) % 7]
  const time = (i) => clockHour(Math.floor(i / 4) % 24) + ":" + clockHour((i % 4) * 15)
  const note = !known ? L("Интервалы недоступны", "No interval data")
    : hours[peak] ? L("Пик в ", "Peak at ") + clockHour(peak) + ":00" : L("Нет активности", "No activity")
  const marks = Array.from(slots, (sec, i) => {
    const tip = "<b>" + esc(durText(sec)) + "</b><span>" + time(i) + "–" + time(i + 1) + "</span>"
    return `<i style="--h:${(100 * Math.min(sec / 900, 1)).toFixed(2)}%"${sec ? ' data-tip="' + esc(tip) + '"' : ""}></i>`
  }).join("")
  const lead = [day.project === "Unknown" ? null : day.project, d.s.agents?.find(a => a.name === day.agent)?.label || day.agent].filter(Boolean)
  return `<div class="dp-detail-head">
      <h3>${esc(headline)} · ${esc(dayLabel(date))}</h3>
      <strong id="dp-value">${printTime(d, day)}</strong>
    </div>
    ${known ? `<div class="dp-slots" aria-hidden="true">${marks}</div>${hourScale()}` : ""}
    <div class="dp-info">
      <span>${note}</span>
      <span id="dp-leaders">${lead.map(esc).join(" · ")}</span>
    </div>`
}

function hourScale() {
  return '<div class="dp-scale" aria-hidden="true"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>'
}

function dayprint(d) {
  const days = d.prints
  // A manual choice, including an empty today, survives background refreshes.
  const selected = days.find((x) => x.date === inspectedDay) || days.slice().reverse().find(x => x.total_seconds > 0) || days[days.length - 1]
  const rows = days.map((day) => {
    const { date, hours, known } = day
    const dt = parseDay(date)
    const wd = WEEKDAYS[(dt.getDay() + 6) % 7]
    const cols = hours.map((sec, h) => {
      const clock = clockHour(h) + ":00–" + clockHour(h + 1) + ":00"
      const tip = "<b>" + esc(known ? durText(sec) : L("Нет данных", "No data")) + "</b><span>" + esc(dayLabel(date)) + " · " + clock + "</span>"
      return `<i${sec ? ' style="--level:' + (16 + 84 * Math.min(sec / 3600, 1)).toFixed(1) + '%"' : ""} data-tip="${esc(tip)}"></i>`
    }).join("")
    const label = wd + ", " + dayLabel(date) + " · " + durText(day.total_seconds)
    return `<button type="button" class="dp-day" data-date="${esc(date)}" aria-label="${esc(label)}" aria-pressed="${date === selected.date}" aria-controls="dp-dial">
      <span class="dp-date">${wd} <b>${dt.getDate()}</b></span>
      <span class="dp-hours" aria-hidden="true">${cols}</span>
      <span class="dp-day-time">${printTime(d, day)}</span>
    </button>`
  }).join("")
  return `<section class="dp-week" aria-labelledby="dp-title">
    <div class="dp-timetable">
      <div class="dp-key">
        <h2 id="dp-title">${L("Ритм недели", "Weekly rhythm")}</h2>
        <span class="dp-legend">0 <i></i><i></i><i></i><i></i>60 ${L("мин", "min")}</span>
      </div>
      ${hourScale()}
      <div class="dp-days" role="group" aria-label="${L("Выбрать день", "Choose a day")}">${rows}</div>
    </div>
    <div class="dp-detail" aria-live="polite" aria-atomic="true" id="dp-dial" data-date="${esc(selected.date)}">${dayDetail(d, selected)}</div>
  </section>`
}

function inspectDay(button) {
  const dial = $("#dp-dial")
  const day = last?.prints?.find((x) => x.date === button.dataset.date)
  if (!dial || !day || dial.dataset.date === day.date) return
  inspectedDay = day.date
  for (const b of $$(".dp-day", app)) b.setAttribute("aria-pressed", b === button)
  dial.dataset.date = day.date
  dial.innerHTML = dayDetail(last, day)
  animateSwap(dial)
}

// Dayprint uses the same live clock as the main KPI. The fine-grained marks
// stay at the last confirmed server snapshot until the next refresh.
function tickDayprint(d) {
  const value = $("#today-row")
  if (value) value.textContent = durShort(todayNow(d))
  const today = d.prints?.find((day) => day.date === d.today.end)
  if (!today) return
  const b = $$(".dp-day", app).find((el) => el.dataset.date === today.date)
  if (!b) return
  $(".dp-day-time", b).innerHTML = printTime(d, today)
  b.setAttribute("aria-label", dayLabel(today.date) + " · " + durText(todayNow(d)))
  if (b.getAttribute("aria-pressed") === "true") $("#dp-value").innerHTML = printTime(d, today)
}

/* ------------------------------------------------------------------ pieces */
function niceTop(maxSec) {
  const h = maxSec / 3600
  const steps = [1 / 12, 1 / 6, 0.25, 0.5, 1, 2, 3, 4, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000]
  const step = steps.find((s) => h / s <= 4) || 10000
  return { step: step * 3600, top: Math.max(1, Math.ceil(h / step)) * step * 3600 }
}
const tickLabel = (sec) => (sec === 0 ? "0" : sec < 3600 ? Math.round(sec / 60) + UM : (sec / 3600).toLocaleString(LOCALE) + UH)

/** points: [{v, label, tip, hl}] */
function bars(points, { avg = 0, sm = false, every = 1 } = {}) {
  const max = Math.max(...points.map((p) => p.v), avg, 60)
  const { step, top } = niceTop(max)
  let grid = ""
  for (let t = 0; t <= top + 1; t += step) grid += `<div class="gl" style="--y:${(t / top) * 100}"><span>${tickLabel(t)}</span></div>`
  const n = points.length
  const gap = n > 40 ? 2 : n > 20 ? 4 : 8
  const bs = points.map((p) => `<div class="b${p.hl ? " hl" : ""}${p.v ? "" : " z"}" data-tip="<b>${durText(p.v)}</b><span>${esc(p.tip)}</span>"><i style="--h:${(p.v / top) * 100}%;--min:${p.v ? 3 : 2}px"></i></div>`).join("")
  const xl = points.map((p) => `<span class="${p.hl ? "hl" : ""}">${esc(p.label)}</span>`).join("")
  const av = avg > 0 ? `<div class="avg" style="--y:${(avg / top) * 100}"></div>` : ""
  return `<div class="chart${sm ? " sm" : ""}" style="--gap:${gap}px">${grid}${av}<div class="bars">${bs}</div><div class="xl" data-every="${every}">${xl}</div></div>`
}

// Keep ticks aligned to bars. Thin labels only when the localized text needs space.
function fitCharts() {
  for (const axis of $$(".chart .xl", app)) {
    const labels = $$("span", axis)
    const bars = $$(".bars .b", axis.parentElement)
    const n = labels.length
    if (!n || !axis.clientWidth) continue
    const gap = Math.min(n > 40 ? 2 : n > 20 ? 4 : 8, Math.floor(axis.clientWidth / n / 3))
    axis.parentElement.style.setProperty("--gap", gap + "px")
    for (const label of labels) label.hidden = false
    const bounds = axis.getBoundingClientRect()
    const ticks = labels.map((label, i) => {
      const box = bars[i].getBoundingClientRect()
      const width = label.getBoundingClientRect().width
      const center = box.left - bounds.left + box.width / 2
      const left = Math.max(0, Math.min(bounds.width - width, center - width / 2))
      return { label, left, right: left + width }
    })
    const width = Math.max(...ticks.map((t) => t.right - t.left))
    const every = Math.max(Number(axis.dataset.every), Math.ceil((width + 6) * n / bounds.width))
    const selected = ticks.find((t) => t.label.classList.contains("hl"))
    const shown = selected ? [selected] : []
    for (const [i, tick] of ticks.entries()) {
      const {label, left, right} = tick
      label.style.left = left + "px"
      if (tick === selected) continue
      label.hidden = i % every !== 0 || shown.some((t) => left < t.right + 5 && right > t.left - 5)
      if (!label.hidden) shown.push(tick)
    }
  }
}

/** Legend for the dashed average line of a chart. */
const avgKey = (avg, label) => (avg > 0 ? `<span class="avg-key"><i></i>${label} <b>${durShort(avg)}</b></span>` : "")

function activityChart(d) {
  const days = d.days
  const todayIso = d.today.end || d.s.end
  if (d.r === "last_year" || d.r === "all_time") {
    const months = new Map()
    for (const x of days) {
      const k = x.date.slice(0, 7)
      months.set(k, (months.get(k) || 0) + x.total_seconds)
    }
    let keys = [...months.keys()]
    if (d.r === "all_time") { // trim empty leading months
      const first = keys.findIndex((k) => months.get(k) > 0)
      keys = first < 0 ? keys.slice(-6) : keys.slice(Math.max(0, Math.min(first, keys.length - 6)))
    }
    const curM = todayIso.slice(0, 7)
    const pts = keys.map((k) => {
      const [y, m] = k.split("-").map(Number)
      return { v: months.get(k), label: MONTHS_SHORT[m - 1], tip: `${MONTHS_SHORT[m - 1]} ${y}`, hl: k === curM }
    })
    const active = pts.filter((p) => p.v > 0)
    const avg = active.length ? active.reduce((a, p) => a + p.v, 0) / active.length : 0
    return { title: L("По месяцам", "By month"), aside: avgKey(avg, L("в среднем за месяц", "monthly average")), html: bars(pts, { avg }) }
  }
  const pts = days.map((x) => {
    const dt = parseDay(x.date)
    const wd = WEEKDAYS[(dt.getDay() + 6) % 7]
    return { v: x.total_seconds, label: days.length <= 7 ? wd : String(dt.getDate()), tip: `${dayLabel(x.date)}, ${wd}`, hl: x.date === todayIso }
  })
  const avg = pts.length ? pts.reduce((a, p) => a + p.v, 0) / pts.length : 0
  return { title: L("По дням", "By day"), aside: avgKey(avg, L("в среднем", "average")), html: bars(pts, { avg, every: pts.length > 14 ? 5 : 1 }) }
}

function hoursChart(d) {
  const hs = Array(24).fill(0)
  for (const {hour, total_seconds} of d.hours.hours) hs[hour] = total_seconds
  const total = hs.reduce((a, b) => a + b, 0)
  if (!total) return { html: empty("clock", L("Пока пусто", "Nothing yet")), aside: "" }
  const peak = hs.indexOf(Math.max(...hs))
  const pts = hs.map((v, h) => ({ v, label: String(h), tip: `${String(h).padStart(2, "0")}:00–${String(h).padStart(2, "0")}:59`, hl: h === peak }))
  const night = (hs.slice(0, 5).reduce((a, b) => a + b, 0) + hs[23]) / total
  const [name, ic] = night > 0.22 || peak < 5 ? [L("ночной вайбкодер", "night owl"), "moon-star"]
    : peak < 12 ? [L("ранняя пташка", "early bird"), "sunrise"] : peak < 18 ? [L("дневной вайбкодер", "daytime vibecoder"), "sun"] : [L("вечерний вайбкодер", "evening vibecoder"), "moon"]
  const hh = String(peak).padStart(2, "0") + ":00", pc = Math.round((hs[peak] / total) * 100)
  return {
    aside: d.s.active_days < 4 ? "" : `<span class="persona" data-tip="<b>${L("Пик", "Peak")} — ${hh}</b><span>${L(`в этот час ${pc}% всего времени`, `${pc}% of all time falls in this hour`)}</span>">${icon(ic)}${name}<i></i>${L("пик", "peak")} ${hh}</span>`,
    html: bars(pts, { sm: true, every: 6 }),
  }
}

function empty(ic, text) {
  return `<div class="empty">${icon(ic)}<span>${esc(text)}</span></div>`
}

const machineIcon = (m) => `<span class="ico">${icon(/server|vps|srv|makey/i.test(m.name) ? "server" : "laptop")}</span>`
const LISTS = {
  projects: [() => L("Проекты", "Projects"), (s) => rows(s.projects, () => `<span class="ico">${icon("folder")}</span>`, undefined, "project")],
  languages: [() => L("Языки", "Languages"), (s) => rows(s.languages, (x) => langIcon(x.name), undefined, "language")],
  agents: [() => L("Агенты", "Agents"), (s) => rows(s.agents, (x) => agentIcon(x.name, x.label), (x) => x.label || x.name, "agent")],
  models: [() => L("Модели", "Models"), (s) => rows(s.models, (x) => modelIcon(x.name), modelName)],
  machines: [() => L("Машины", "Machines"), (s) => rows(s.machines, machineIcon, undefined, "machine")],
}
const GROUPS = { what: ["projects", "languages"], who: ["agents", "models", "machines"] }
const picked = (g) => (GROUPS[g].includes(localStorage.getItem("vt-tab-" + g)) ? localStorage.getItem("vt-tab-" + g) : GROUPS[g][0])

/** A card with a segmented switch between related breakdowns (one list at a time). */
function tabbed(g, d) {
  const cur = picked(g)
  const seg = GROUPS[g].map((k) => `<button role="tab" id="list-${k}" data-k="${k}" aria-controls="rows-${g}" tabindex="${k === cur ? 0 : -1}" aria-selected="${k === cur}">${LISTS[k][0]()}</button>`).join("")
  return `<section class="card panel c6 tabbed"><div class="panel-h"><div class="seg" role="tablist" aria-label="${g === "what" ? L("Проекты и языки", "Projects and languages") : L("Агенты и инструменты", "Agents and tools")}" data-g="${g}">${seg}</div></div><div class="tb" id="rows-${g}" role="tabpanel" aria-labelledby="list-${cur}">${LISTS[cur][1](d.s)}</div></section>`
}

function heatmap(d) {
  const cells = d.cal.data || []
  if (!cells.length) return { html: empty("calendar", L("Нет данных", "No data")), aside: "" }
  const first = parseDay(cells[0].date)
  const off = (first.getDay() + 6) % 7
  const todayIso = d.today.end || d.s.end
  let html = "<i class=\"e\"></i>".repeat(off)
  const months = []
  let lastM = -1
  cells.forEach((c, i) => {
    const col = Math.floor((off + i) / 7)
    const dt = parseDay(c.date)
    if (dt.getMonth() !== lastM && dt.getDate() <= 7) { months.push([col, MONTHS_SHORT[dt.getMonth()]]); lastM = dt.getMonth() }
    const wd = WEEKDAYS[(dt.getDay() + 6) % 7]
    const tip = `<b>${c.total_seconds ? durText(c.total_seconds) : L("ничего", "nothing")}</b><span>${dayLabel(c.date)} ${dt.getFullYear()}, ${wd}</span>`
    html += `<i data-l="${c.level || 0}"${c.date === todayIso ? ' class="today"' : ""} style="--d:${col * 14 + ((off + i) % 7) * 8}ms" data-tip="${esc(tip)}"></i>`
  })
  const cols = Math.ceil((off + cells.length) / 7)
  let mHtml = ""
  months.forEach(([col, name], i) => {
    const next = months[i + 1]?.[0] ?? cols
    if (next - col >= 3) mHtml += `<span style="grid-column:${col + 1} / span ${next - col}">${name}</span>`
  })
  const sum = cells.reduce((a, c) => a + c.total_seconds, 0)
  const active = cells.filter((c) => c.total_seconds > 0)
  const best = active.reduce((a, c) => (c.total_seconds > (a?.total_seconds || 0) ? c : a), null)
  const stats = [
    [L("За год", "Last year"), durShort(sum)],
    [L("Активных дней", "Active days"), num(active.length)],
    [L("В активный день", "Per active day"), active.length ? durShort(sum / active.length) : "—"],
    [L("Лучший день", "Best day"), best ? `${durShort(best.total_seconds)}<small>${dayLabel(best.date)}</small>` : "—"],
  ]
  return {
    html: `<div class="heat-wrap"><div class="heat-scroll"><div class="heat" data-cols="${cols}">
      <span></span><div class="months" style="grid-template-columns:repeat(${cols}, var(--c))">${mHtml}</div>
      <div class="wd"><span>${WEEKDAYS[0]}</span><span></span><span>${WEEKDAYS[2]}</span><span></span><span>${WEEKDAYS[4]}</span><span></span><span></span></div>
      <div class="cells">${html}</div>
    </div></div>
    <div class="hstats">${stats.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join("")}</div></div>`,
    aside: `<span class="heat-legend">${L("меньше", "less")}<i></i><i></i><i></i><i></i><i></i>${L("больше", "more")}</span>`,
  }
}

function tokensPanel(d) {
  const t = d.s.totals?.tokens || {}
  const total = tokensOf(t)
  if (!total) return null
  const parts = [["in", L("Вход", "Input"), t.input], ["out", L("Выход", "Output"), t.output], ["rs", L("Рассуждения", "Reasoning"), t.reasoning], ["cr", L("Чтение кэша", "Cache read"), t.cache_read], ["cw", L("Запись кэша", "Cache write"), t.cache_write]].filter((p) => p[2] > 0)
  const stack = parts.map(([c, n, v], i) => `<i class="c-${c}" style="flex:${v};--d:${i * 90}ms" data-tip="<b>${compact(v)}</b><span>${n}</span>"></i>`).join("")
  const leg = parts.map(([c, n, v]) => `<div class="r"><span class="n"><i class="c-${c}"></i>${n}</span><span class="vv">${compact(v)}</span><span class="p">${share(v / total)}</span></div>`).join("")
  return { aside: `${compact(total)} ${L("всего", "total")}`, html: `<div class="stack">${stack}</div><div class="kv">${leg}</div>` }
}

// tokens of a session inside the selected period; cache reads repeat the whole context on every step
const tokTip = (t = {}) => `<b>${compact(tokensOf(t))} ${L("токенов за период", "tokens in this period")}</b><div class="tv">${[
  [L("Вход", "Input"), t.input], [L("Выход", "Output"), t.output], [L("Рассуждения", "Reasoning"), t.reasoning],
  [L("Чтение кэша", "Cache read"), t.cache_read], [L("Запись кэша", "Cache write"), t.cache_write],
].filter(([, v]) => v).map(([k, v]) => `<p><span>${k}</span><em>${compact(v)}</em></p>`).join("")}</div>`

/* Small reports keep their measurement scale and their full charts. The
 * initial view lists just the days/hours that actually contributed time. */
const opened = new Set()
const sparseDays = d => d.s.active_days > 0 && d.s.active_days <= 3
const inProgress = d => d.s.total_seconds > 0 || d.s.live_until_ms
const timeHTML = sec => sec > 0 && sec < 60 ? `&lt;1<span class="u">${UM}</span>` : durHTML(sec)

function fold(name, title, more, full, preview = "") {
  return `<details class="report-fold" data-report="${name}"${opened.has(name) ? " open" : ""}>
    <summary id="toggle-${name}"><span class="report-title">${title}</span>
      <span class="fold-action"><span>${more}</span><span>${L("Свернуть", "Collapse")}</span>${icon("chevron-down")}</span>
    </summary>${full}</details>${preview}`
}

function shortRows(points, total) {
  return `<div class="time-list">${points.map(({ label, note, seconds, today }) => {
    const fraction = Math.min(1, seconds / total)
    return `<div class="time-row">
      <span class="time-label">${label}</span>${note ? `<span class="time-note">${note}</span>` : ""}
      <span class="time-meter" data-tip="${share(fraction)}"><i style="width:${fraction * 100}%"></i></span>
      <strong${today ? ' id="today-row"' : ""}>${esc(durShort(seconds))}</strong></div>`
  }).join("")}</div>`
}

function hourly(d) {
  const hrs = hoursChart(d)
  const all = panel("dp-period", d.r === "today" ? L("Сегодня по часам", "Today by hour") : L("По часам", "By hour"), hrs.html, hrs.aside)
  const active = d.hours.hours.filter(x => x.total_seconds > 0)
  if (active.length > 5 || !active.length) return all
  const points = active.map(x => ({
    label: `${clockHour(x.hour)}:00–${clockHour(x.hour + 1)}:00`,
    seconds: x.total_seconds,
  }))
  return fold("hours", L("Активные часы", "Active hours"), L("Все часы", "All hours"), all,
    shortRows(points, active.reduce((sum, h) => sum + h.total_seconds, 0)))
}

function rhythm(d) {
  if (d.r === "today") return hourly(d)
  const chart = d.prints ? null : activityChart(d)
  const full = chart ? panel("dp-period", chart.title, chart.html, chart.aside) : dayprint(d)
  const active = (d.prints || d.days).filter(x => x.total_seconds > 0)
  if (!sparseDays(d) || !active.length || active.length > 3) return full
  const points = active.map(x => {
    const date = parseDay(x.date)
    const year = x.date.slice(0, 4) === d.s.end.slice(0, 4) ? "" : ` ${date.getFullYear()}`
    const label = `${WEEKDAYS[(date.getDay() + 6) % 7]}, ${dayLabel(x.date)}${year}`
    const agent = d.s.agents?.find(a => a.name === x.agent)
    const project = x.project === "Unknown" ? null : x.project
    const lead = [agent?.label || x.agent, project].filter(Boolean).join(" · ")
    const top = x.mixed ? L("В топе: ", "Top: ") : ""
    const note = lead ? `${x.agent ? agentIcon(x.agent) : ""}<span data-tip="${esc(esc(top + lead))}">${esc(top + lead)}</span>` : ""
    return { label, note, seconds: x.total_seconds, today: x.date === d.today.end }
  })
  const average = esc(durShort(d.s.daily_average_active_days.total_seconds))
  const title = L("Активные дни", "Active days") + (active.length > 1
    ? `<small>${L("В среднем", "Average")} · ${average}</small>` : "")
  return fold("days", title, d.prints ? L("Вся неделя", "Full week") : L("График", "Chart"), full, shortRows(points, d.s.total_seconds))
}

let filters = { query: "", sort: "recent", offset: 0, by: null }
let sessionTimer = 0, sessionRequest = null

function sessionTools(d) {
  const hint = L("Название или путь проекта", "Title or project path")
  const sorts = { recent: L("Сначала новые", "Newest first"), active: L("По времени работы", "Most active"), oldest: L("Сначала старые", "Oldest first") }
  const single = d.ses.total === 1 && filters.sort === "recent"
  const form = `<form role="search" class="session-tools"><input type="search" autocomplete="off" maxlength="200" id="session-query" value="${esc(filters.query)}" placeholder="${hint}" aria-label="${hint}" aria-controls="session-results">
    <select id="session-sort"${single ? " hidden" : ""} aria-controls="session-results" aria-label="${L("Сортировка сессий", "Sort sessions")}">
      ${Object.entries(sorts).map(([k,v]) => `<option value="${k}"${filters.sort === k ? " selected" : ""}>${v}</option>`).join("")}
    </select></form>`
  if (filters.query.trim() || filters.sort !== "recent") opened.add("search")
  const tools = d.ses.total <= 3
    ? fold("search", L("История сессий", "Session history"), single ? L("Поиск", "Search") : L("Поиск и сортировка", "Search and sort"), form)
    : form
  return tools + '<div class="session-filter" hidden></div><div id="session-results" class="session-results"></div>'
}

function filtered() {
  return !!(filters.by || filters.query.trim() || filters.offset || filters.sort !== "recent")
}

function sessionStamp(iso, d) {
  return new Date(iso).toLocaleString(LOCALE, {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: d.s.timezone,
  })
}

function sessionList(page) {
  const { data: items, total, offset, limit } = page
  if (!items.length) {
    const narrowed = filters.by || filters.query.trim()
    return `<div class="dash-notice" role="status"><span>${narrowed ? L("Ничего не найдено.", "No matching sessions.") : L("В этом периоде нет сессий.", "No sessions in this period.")}</span>
      ${narrowed ? `<button type="button" class="btn btn-ghost" data-reset-sessions>${L("Сбросить фильтры", "Reset filters")}</button>` : ""}</div>`
  }
  const list = items.map((x, i) => {
    const title = x.title || x.project || L("Без названия", "Untitled")
    const agent = x.agent_label || x.agent
    const meta = [agent, x.title && x.project, x.model].filter(Boolean).map(esc).join(" · ")
    const tk = tokensOf(x.tokens)
    const started = x.started_at ? new Date(x.started_at).toLocaleString(LOCALE, {
      day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: last.s.timezone,
    }) : "—"
    const facts = [
      [L("Сессия", "Session"), title],
      [L("Начало", "Started"), started], [L("Проект", "Project"), x.project || "—"],
      [L("Агент", "Agent"), agent], [L("Модель", "Model"), x.model || "—"],
      [L("Промпты", "Prompts"), num(x.prompts)], [L("Вызовы инструментов", "Tool calls"), num(x.tool_calls)],
      [L("Активное время", "Active time"), durText(x.active?.total_seconds || 0)], [L("Токены", "Tokens"), num(tk)],
    ]
    return `<details class="session-item" data-session="${esc(x.id)}">
      <summary class="se" style="--d:${Math.min(i, 5) * 30}ms">${agentIcon(x.agent, agent)}
        <span class="t"><b>${esc(title)}</b><span>${meta}</span></span>
        <span class="tk"${tk ? ` data-tip="${esc(tokTip(x.tokens))}"` : ""}>${tk ? icon("coins") + compact(tk) : ""}</span>
        <span class="d">${esc(durShort(x.active?.total_seconds || 0))}</span>
        <time class="a" datetime="${esc(x.ended_at)}">${esc(last.ses.total <= 3 && x.ended_at ? sessionStamp(x.ended_at, last) : ago(x.ended_at))}</time>
      </summary><div class="session-details">${facts.map(([k,v]) => `<div><span>${k}</span><b>${esc(v)}</b></div>`).join("")}</div>
    </details>`
  }).join("")
  if (total <= limit) return `<div class="ses">${list}</div>`
  return `<div class="ses">${list}</div><div class="session-pager" data-offset="${offset}">
    <span role="status">${num(offset + 1)}–${num(offset + items.length)} ${L("из", "of")} ${num(total)}</span>
    <button type="button" class="btn btn-ghost" data-page="prev"${offset ? "" : " disabled"}>${L("Назад", "Back")}</button>
    <button type="button" class="btn btn-ghost" data-page="next"${offset + items.length < total ? "" : " disabled"}>${L("Дальше", "Next")}</button>
  </div>`
}

function stopSessionRequest() {
  clearTimeout(sessionTimer)
  sessionTimer = 0
  sessionRequest?.abort()
  sessionRequest = null
}

// Keep the currently displayed page with its panel. Changing language should
// never reset a search, restart a pending request or re-fetch a filtered list.
const sessionPages = new WeakMap()

function syncSessionTools() {
  const chip = $(".session-filter")
  chip.hidden = !filters.by
  chip.innerHTML = filters.by ? `<span>${esc(filters.by.label)}</span><button type="button" class="btn btn-ghost" data-clear-filter>${L("Снять фильтр", "Clear filter")}</button>` : ""
  $("#session-query").value = filters.query
  $("#session-sort").value = filters.sort
}

function showSessionPage(result, page) {
  const showSingle = last.ses.total === 1 && !sessionPages.has(result)
  sessionPages.set(result, page)
  const expanded = new Set($$(".session-item[open]", result).map(x => x.dataset.session))
  const focused = document.activeElement.closest(".session-item")?.dataset.session
  result.innerHTML = sessionList(page)
  for (const item of $$(".session-item", result)) {
    item.open = showSingle || expanded.has(item.dataset.session)
    if (focused && item.dataset.session === focused) $("summary", item).focus({ preventScroll: true })
  }
}

function sessionError(result) {
  result.insertAdjacentHTML("afterbegin", `<div class="dash-notice" role="status" data-session-error>
    <span>${L("Не удалось обновить список сессий.", "Could not update the session list.")}</span>
    <button type="button" class="btn btn-ghost" data-session-retry>${L("Повторить", "Retry")}</button>
  </div>`)
}

function relabelSessions() {
  const result = $("#session-results")
  if (!result) return
  syncSessionTools()
  const page = sessionPages.get(result)
  const error = $("[data-session-error]", result)
  if (page) showSessionPage(result, page)
  if (error) {
    error.remove()
    sessionError(result)
  }
}

async function loadSessions({ showPage = false, animate = true } = {}) {
  stopSessionRequest()
  const result = $("#session-results")
  if (!result || !last || view !== "sessions") return
  syncSessionTools()
  const req = new AbortController()
  sessionRequest = req
  const timeout = setTimeout(() => req.abort(), 20000)
  const params = new URLSearchParams({ range: last.r, sort: filters.sort, offset: filters.offset, limit: PAGE_SIZE })
  if (filters.query.trim()) params.set("q", filters.query.trim())
  if (filters.by) params.set(filters.by.field, filters.by.value)
  result.querySelector("[data-session-error]")?.remove()
  result.setAttribute("aria-busy", "true")
  try {
    const page = !filtered() ? last.ses : await api("sessions?" + params.toString(), req.signal)
    if (sessionRequest !== req || !result.isConnected) return
    if (!page.data.length && filters.offset > 0) {
      filters.offset = Math.max(0, Math.floor((page.total - 1) / PAGE_SIZE) * PAGE_SIZE)
      return loadSessions({ showPage, animate })
    }
    showSessionPage(result, page)
    if (animate) animateSwap(result)
    if (showPage) {
      const target = $("summary", result) || $("#session-query")
      target.focus({ preventScroll: true })
      bringIntoView($("#view-sessions"))
    }
  } catch (e) {
    if (sessionRequest !== req) return
    if (e.auth) return gate()
    sessionError(result)
  } finally {
    clearTimeout(timeout)
    if (sessionRequest === req) {
      sessionRequest = null
      result.setAttribute("aria-busy", "false")
    }
  }
}

function sectionTabs(d) {
  return `<div class="dash-nav" role="tablist" aria-label="${L("Раздел дашборда", "Dashboard section")}">
    ${Object.entries(VIEWS).map(([v,label]) => `<button type="button" role="tab" class="dash-tab" id="tab-${v}"
      data-view="${v}" aria-selected="${v === view}" aria-controls="view-${v}" tabindex="${v === view ? 0 : -1}">${label}${v === "sessions" && d.ses.total ? `<span class="view-count">${num(d.ses.total)}</span>` : ""}</button>`).join("")}
  </div>`
}

function section(v, body) {
  return `<section class="dash-view" name="report" id="view-${v}" role="tabpanel" aria-labelledby="tab-${v}" tabindex="0"${view === v ? "" : " hidden"}>${body}</section>`
}

function setView(next, { push = true, drill = false } = {}) {
  if (!Object.hasOwn(VIEWS, next)) return
  const changed = next !== view
  view = next
  if (!changed && !drill) return
  if (push && changed) writeURL(true)
  if (!last || !$("#view-" + next)) return
  for (const b of $$(".dash-tab")) {
    b.setAttribute("aria-selected", b.dataset.view === view)
    b.tabIndex = b.dataset.view === view ? 0 : -1
  }
  for (const pane of $$(".dash-view")) pane.hidden = pane.id !== "view-" + view
  if (view === "breakdown") renderBreakdown(last)
  if (changed) animateSwap($("#view-" + view))
  if (view === "sessions") loadSessions({ animate: false })
  else stopSessionRequest()
  if (drill) {
    $("#tab-sessions").focus({ preventScroll: true })
    bringIntoView($(".dash-nav"))
  }
  scheduleLayout()
}

function bringIntoView(el) {
  const top = el.getBoundingClientRect().top
  const nav = $(".topbar")
  const offset = getComputedStyle(nav).position === "sticky" ? nav.getBoundingClientRect().height : 0
  if (top < offset || top > innerHeight * .55) scrollTo({ top: scrollY + top - offset - 16, behavior: motionAllowed() ? "smooth" : "instant" })
}

function writeURL(push = false) {
  const url = new URL(location.href)
  url.searchParams.set("range", range)
  url.searchParams.set("view", view)
  if (url.href !== location.href) history[push ? "pushState" : "replaceState"](null, "", url)
}


function panel(cls, title, body, aside = "") {
  return `<section class="card panel ${cls}"><div class="panel-h"><h2>${title}</h2>${aside ? `<span class="aside">${aside}</span>` : ""}</div>${body}</section>`
}

/* ------------------------------------------------------------------ render */
// Build the 365 calendar cells and charts only when their tab is shown.
// A fresh dashboard render replaces the panel, invalidating it automatically.
function annual(d) {
  const active = d.cal.data.filter(x => x.total_seconds > 0)
  if (!active.length) return ""
  const { html, aside } = heatmap(d)
  const title = L("Активность за год", "Yearly activity")
  if (active.length > 14) return panel("c12", title, html, aside)
  const count = active.length
  const total = durShort(active.reduce((sum, x) => sum + x.total_seconds, 0))
  const summary = `${title}<small>${num(count)} ${pw(count, DAYS_RU, ["day", "days"])} · ${esc(total)}</small>`
  return `<section class="c12 report-year">${fold("year", summary, L("Календарь", "Calendar"), html + aside)}</section>`
}

function renderBreakdown(d) {
  const pane = $("#view-breakdown")
  if (pane.firstElementChild) return
  const tk = tokensPanel(d)
  const hours = d.r !== "today" && d.hours.hours.some(h => h.total_seconds > 0) ? hourly(d) : ""
  const work = workPanel(d.s, { showSessions: true })
  pane.innerHTML = `<div class="grid">
      ${panel(tk || hours ? "c6 work" : "c12 work work-wide", L("Работа ИИ", "AI work"), work)}
      ${tk ? panel("c6", L("Состав токенов", "Token mix"), tk.html, tk.aside) : ""}
      ${hours ? `<section class="report-hours ${tk ? "c12" : "c6"}">${hours}</section>` : ""}
      ${annual(d)}
    </div>`
}

function noActivity(d) {
  if (d.ses.total) {
    return `<div class="dash-notice"><span>${L("Сессии уже есть, но активное время пока не записано.", "Sessions recorded. No active time logged yet.")}</span>
      <button class="btn btn-ghost" type="button" data-sessions>${L("Открыть сессии", "View sessions")}</button></div>`
  }
  return `<div class="dash-notice"><span>${L("За этот период активности пока нет.", "No activity in this period yet.")}</span>
    ${d.r === "all_time"
      ? `<a class="btn btn-ghost" href="/#install">${L("Подключить агента", "Connect an agent")}</a>`
      : `<button class="btn btn-ghost" type="button" data-show-history>${L("За всё время", "View all time")}</button>`}</div>`
}

function render(d, animate = false, relabel = false) {
  const { s, prev, streaks } = d
  const total = (s.total_seconds || 0) + liveExtra(s, d)
  let delta = ""
  if (prev && prev.total_seconds > 0) {
    const p = ((total - prev.total_seconds) / prev.total_seconds) * 100
    const up = p >= 0
    delta = `<span class="delta ${up ? "up" : "down"}" data-tip="<b>${durText(prev.total_seconds)}</b><span>${PREV[d.r].replace(/^(ко?|vs) /, "")}</span>">${icon(up ? "trending-up" : "trending-down")}${up ? "+" : "−"}${Math.abs(Math.round(p))}% ${PREV[d.r]}</span>`
  }
  const years = s.start.slice(0, 4) !== s.end.slice(0, 4)
  const dateLabel = iso => dayLabel(iso) + (years ? " " + iso.slice(0, 4) : "")
  const span = s.start === s.end ? dateLabel(s.start) : `${dateLabel(s.start)} — ${dateLabel(s.end)}`
  const todaySec = todayNow(d)
  const goalPct = Math.min(100, (todaySec / (goalH * 3600)) * 100)
  const tkTotal = tokensOf(s.totals?.tokens)
  const kpi2 = d.r === "today" || sparseDays(d) || !inProgress(d)
    ? { k: L("Сессии", "Sessions"), id: "k-ses", v: d.ses.total, fmt: (v) => Math.round(v), sub: `<b>${num(s.totals?.prompts)}</b> ${pw(s.totals?.prompts || 0, PROMPTS_RU, ["prompt", "prompts"])}${s.totals?.tool_calls ? `<span class="xs"> · <b>${num(s.totals.tool_calls)}</b>${L(" инстр.", " tools")}</span>` : ""}` }
    : { k: L("За день", "Daily average"), id: "k-avg", v: s.daily_average?.total_seconds || 0, fmt: timeHTML, sub: s.best_day?.date ? L(`лучший: <b>${esc(durShort(s.best_day.total_seconds))}</b><span class="xs">, ${dayLabel(s.best_day.date)}</span>`, `best: <b>${esc(durShort(s.best_day.total_seconds))}</b><span class="xs">, ${dayLabel(s.best_day.date)}</span>`) : "" }
  const streakSub = streaks.current > 1 && streaks.current >= streaks.longest
    ? `${icon("sparkles")}<b>${L("это рекорд!", "a new record!")}</b>`
    : `${L("рекорд: ", "record: ")}<b>${streaks.longest || 0}</b> ${pw(streaks.longest || 0, DAYS_RU, ["day", "days"])}`
  const perMin = tkTotal / Math.max(1, (s.total_seconds || 0) / 60)
  const notice = inProgress(d) ? "" : noActivity(d)
  const overview = notice || `${rhythm(d)}<div class="grid">${tabbed("what", d)}${tabbed("who", d)}</div>`
  const active = document.activeElement
  const focusedId = app.contains(active) && active.id
  const querySelection = focusedId === "session-query" ? [active.selectionStart, active.selectionEnd] : null
  const priorSessions = view === "sessions" && !animate ? $("#session-results") : null
  const focusedRow = active.closest(".session-item")?.dataset.session
  const focusedDay = document.activeElement?.closest(".dp-day")?.dataset.date

  app.classList.toggle("anim", animate && motionAllowed())
  app.innerHTML = `
    <header class="dh">
      <div class="dh-top"><span class="dh-range">${esc(span)}<i></i><span class="tz">${esc(s.timezone || "")}</span></span>${statusHTML(d)}</div>
      <div class="dh-main"><h1 id="dash-title"><span id="h-total">0</span> <span class="dh-per">${PER[d.r]}</span></h1>${delta}</div>
    </header>
    <section class="card kstrip c12 ${tkTotal ? "" : "trio"}" aria-label="${L("Показатели", "Key stats")}">
        <button class="kc click" type="button" id="kpi-goal" aria-haspopup="dialog" aria-controls="goal-dialog" aria-label="${L("Изменить цель на день", "Change daily goal")}" aria-describedby="goal-tag goal-sub" data-tip="<b>${L("Цель на день", "Daily goal")}</b><span>${L("Изменить цель", "Change target")}</span>">
          <span class="kl">${L("Сегодня", "Today")}<span class="tag" id="goal-tag">${L(`цель ${goalH} ч`, `goal ${goalH} h`)}</span></span>
          <span class="kn" id="k-today">0</span>
          <span class="kx" id="goal-bar" aria-hidden="true"></span>
          <span class="ks" id="goal-sub">${goalSub(todaySec)}</span>
        </button>
        <div class="kc">
          <div class="kl">${kpi2.k}</div>
          <div class="kn" id="${kpi2.id}">0</div><div class="kx"></div>
          <div class="ks">${kpi2.sub}</div>
        </div>
        <div class="kc">
          <div class="kl">${L("Серия", "Streak")}${streaks.current ? icon("flame", "fl") : ""}</div>
          <div class="kn"><span id="k-streak">0</span><span class="u"> ${pw(streaks.current || 0, DAYS_RU, ["day", "days"])}</span></div><div class="kx"></div>
          <div class="ks">${streakSub}</div>
        </div>
        ${tkTotal ? `<div class="kc">
          <div class="kl">${L("Токены", "Tokens")}</div>
          <div class="kn" id="k-tokens">0</div><div class="kx"></div>
          <div class="ks"><b>${compact(perMin)}</b> ${L("в минуту", "per minute")}</div>
        </div>` : ""}
      </section>

    ${sectionTabs(d)}
    ${section("overview", overview)}
    ${section("breakdown", notice)}
    ${section("sessions", d.ses.total ? sessionTools(d) : notice)}`

  if (view === "breakdown") renderBreakdown(d)
  if (priorSessions) $("#session-results")?.replaceWith(priorSessions)
  if (view === "sessions") {
    if (relabel) relabelSessions()
    else loadSessions({ animate: false })
  }
  if (focusedId) document.getElementById(focusedId)?.focus({ preventScroll: true })
  if (querySelection) $("#session-query")?.setSelectionRange(...querySelection)
  if (focusedRow) $$(".session-item").find(x => x.dataset.session === focusedRow)?.querySelector("summary")?.focus({ preventScroll: true })
  // Keep the selected day focused across a quiet refresh.
  if (focusedDay) $$(".dp-day", app).find((b) => b.dataset.date === focusedDay)?.focus({ preventScroll: true })
  const paint = (id, value, fmt, key) => animate && motionAllowed()
    ? countUp($(id), value, fmt, 360, key) : setCount($(id), value, fmt, key)
  paint("#h-total", total, timeHTML, "total")
  paint("#k-today", todaySec, timeHTML, "today")
  paint("#" + kpi2.id, kpi2.v, kpi2.fmt, kpi2.id)
  paint("#k-streak", streaks.current || 0, (v) => Math.round(v), "streak")
  paint("#k-tokens", tkTotal, (v) => compact(v).replace(/ (\S+)$/, '<span class="u"> $1</span>'), "tokens")
  setGoalBar(goalPct)
  $("#kpi-goal").addEventListener("click", openGoal)
  scheduleLayout()
  renderedAt = Date.now()
  tickKey = ""
}

/** The breakdown switches render from the data already on the page. */
function switchList(b) {
  const box = b.closest(".seg"), g = box?.dataset.g
  if (!g || !last || b.getAttribute("aria-selected") === "true") return
  localStorage.setItem("vt-tab-" + g, b.dataset.k)
  for (const x of $$("button", box)) {
    x.setAttribute("aria-selected", x === b)
    x.tabIndex = x === b ? 0 : -1
  }
  const tb = box.closest(".tabbed").querySelector(".tb")
  tb.innerHTML = LISTS[b.dataset.k][1](last.s)
  tb.setAttribute("aria-labelledby", b.id)
  animateSwap(tb)
}

function statusHTML(d) {
  const lastSes = d.ses.data?.[0]
  if (!isLive(d)) {
    const stamp = lastSes?.ended_at && d.ses.total <= 3 ? esc(sessionStamp(lastSes.ended_at, d)) : ago(lastSes?.ended_at)
    const text = lastSes ? L("последняя сессия ", "last session ") + stamp : L("за период нет сессий", "no sessions in this period")
    return `<span class="status" id="status"><span class="dot"></span>${text}</span>`
  }
  const p = pauseMin(d)
  if (p < 3) return `<span class="status on" id="status"><span class="live"></span>${L("вайбкодишь прямо сейчас", "vibecoding right now")}</span>`
  const left = Math.max(1, Math.ceil((d.today.live_until_ms - d.today.as_of_ms - sinceFetch(d)) / 60e3))
  return `<span class="status on" id="status" data-tip="<b>${L("Пауза пока засчитывается", "The pause still counts")}</b><span>${L(`ИИ ещё может работать (долгая команда, генерация). Если за ${left} мин ничего не придёт или ты отправишь новый промпт — пауза не засчитается`, `The AI may still be working (a long command, generation). If nothing arrives in ${left} min or you send a new prompt, the pause is not counted`)}</span>"><span class="live"></span>${L(`пауза ${p} мин`, `pause ${p} min`)}</span>`
}

/** Once a second: advance the live numbers (only touches the DOM when a shown minute changes). */
function liveTick() {
  const d = last
  if (!d || document.visibilityState !== "visible" || Date.now() - renderedAt < 1500 || !$("#k-today")) return
  if (expired(d) && !d.expiring) {   // the open pause ran out: a break — fetch the numbers without it
    d.expiring = true
    load({ quiet: true })
  }
  const todaySec = todayNow(d), total = (d.s.total_seconds || 0) + liveExtra(d.s, d), live = isLive(d)
  const key = `${Math.floor(todaySec / 60)}|${Math.floor(total / 60)}|${live}|${pauseMin(d)}`
  if (key === tickKey) return
  tickKey = key
  tickDayprint(d)
  setCount($("#k-today"), todaySec, timeHTML, "today")
  setCount($("#h-total"), total, timeHTML, "total")
  $("#goal-sub").innerHTML = goalSub(todaySec)
  setGoalBar(Math.min(100, (todaySec / (goalH * 3600)) * 100))
  const st = $("#status")
  if (st) st.outerHTML = statusHTML(d)
}

/** Sizes heatmap cells to fill the card (10–16px), scrolling only on narrow screens. */
function fitHeat() {
  const hs = $(".heat-scroll"), h = $(".heat")
  if (!hs || !h || !hs.clientWidth) return
  const cols = Number(h.dataset.cols) || 53
  const c = Math.max(10, Math.min(16, Math.floor((hs.clientWidth - 30) / cols - 3)))
  h.style.setProperty("--c", c + "px")
  hs.scrollLeft = hs.scrollWidth
}

function goalSub(sec) {
  const left = goalH * 3600 - sec
  const pct = Math.round((sec / (goalH * 3600)) * 100)
  return left > 0 ? L(`<b>${pct}%</b> цели<span class="xs"> · ещё ${durShort(left)}</span>`, `<b>${pct}%</b> of goal<span class="xs"> · ${durShort(left)} to go</span>`) : L(`${icon("check")}<b>цель выполнена</b><span class="xs"> · ${pct}%</span>`, `${icon("check")}<b>goal reached</b><span class="xs"> · ${pct}%</span>`)
}

function openGoal() {
  $(".goal-options", goalDialog).innerHTML = Array.from({ length: 9 }, (_, i) =>
    `<button type="button" data-hours="${i+2}" aria-pressed="${goalH === i+2}">${i+2} ${UH}</button>`).join("")
  goalDialog.showModal()
  $('button[aria-pressed="true"]', goalDialog)?.focus()
}

function updateGoal(hours) {
  if (hours < 2 || hours > 10 || !Number.isInteger(hours)) return
  goalH = hours
  const sec = todayNow(last)
  localStorage.setItem("vt-goal", goalH)
  const pct = Math.min(100, (sec / (goalH * 3600)) * 100)
  $("#goal-tag").textContent = L(`цель ${goalH} ч`, `goal ${goalH} h`)
  $("#goal-sub").innerHTML = goalSub(sec)
  setGoalBar(pct)
  goalDialog.close()
  toast(L(`Цель на день: ${hours} ч`, `Daily goal: ${hours} h`))
}

function setGoalBar(pct) {
  const g = $("#goal-bar")
  if (!g) return
  g.classList.toggle("done", pct >= 100)
  g.style.setProperty("--p", pct + "%")
}

/* ------------------------------------------------------------------ flow */
let layoutFrame = 0

function chooseRange(next, push = true) {
  if (!RANGES.includes(next)) return
  if (range !== next) {
    opened.clear()
    inspectedDay = null
    filters.offset = 0
    stopSessionRequest()
  }
  range = next
  localStorage.setItem("vt-range", range)
  for (const b of $$("#ranges button")) {
    b.setAttribute("aria-selected", b.dataset.value === range)
    b.tabIndex = b.dataset.value === range ? 0 : -1
  }
  syncTabs?.(false)
  writeURL(push)
}

function showStatus(label = "", retry = "") {
  message.hidden = !label
  message.innerHTML = label ? `<span>${esc(label)}</span>${retry ?
    `<button type="button" class="btn btn-ghost" data-retry-range="${esc(retry)}">${L("Повторить", "Retry")}</button>` : ""}` : ""
}

function firstError() {
  app.innerHTML = `<section class="dash-notice" role="status"><h1 id="dash-title">${L("Не удалось загрузить статистику", "Could not load stats")}</h1>
    <button class="btn btn-primary" type="button" data-retry>${L("Повторить", "Try again")}</button></section>`
  app.setAttribute("aria-busy", "false")
}

async function load({ quiet = false, force = false } = {}) {
  if (quiet && request) return
  request?.abort()
  const req = new AbortController(), target = range, hit = cache.get(target)
  request = req
  const btn = $("#refresh")
  btn.classList.add("spin")
  showStatus()
  if (!quiet) app.setAttribute("aria-busy", "true")
  const pending = last && !hit && target !== last.r && setTimeout(() => {
    if (request === req) showStatus(L("Загружаю другой период…", "Loading selected period…"))
  }, 240)
  const timeout = setTimeout(() => req.abort(), 20000)
  try {
    if (hit && !quiet && !force) {
      last = hit
      render(hit, true)
      if (Date.now() - hit.at < 5000) return
      quiet = true
    } else if (!last && !$(".sk-load", app)) skeleton()
    const d = await fetchAll(target, req.signal)
    if (request !== req || target !== range) return
    last = d
    cache.set(target, d)
    showStatus()
    render(d, !quiet)
  } catch (e) {
    if (request !== req) return
    req.abort() // Do not leave sibling fetches running after a failed batch.
    if (e.auth) return gate()
    if (!last) return firstError()
    if (last.r !== target) chooseRange(last.r, false)
    showStatus(L("Обновить не удалось. Остались предыдущие данные.", "Update failed. Showing previous data."), target)
  } finally {
    clearTimeout(timeout)
    if (pending) clearTimeout(pending)
    if (request === req) {
      request = null
      btn.classList.remove("spin")
      app.setAttribute("aria-busy", "false")
    }
  }
}

function start() {
  $("#ranges").hidden = $("#refresh").hidden = $("#account").hidden = false
  if (!syncTabs) {
    syncTabs = tabs($("#ranges"), (v) => {
      chooseRange(v)
      load()
    })
  }
  chooseRange(range, false)
  api("agents").then(a => registerAgents(a.custom), () => {})
  load()
  clearInterval(timer)
  timer = setInterval(() => document.visibilityState === "visible" && load({ quiet: true }), REFRESH_MS)
}

function scheduleLayout() {
  cancelAnimationFrame(layoutFrame)
  layoutFrame = requestAnimationFrame(() => {
    fitHeat()
    fitCharts()
  })
}

async function boot() {
  app.setAttribute("aria-busy", "true")
  skeleton()
  try {
    clearLegacyKey()
    const c = await authConfig()
    if (!c.user) return gate()
    const a = $("#account")
    a.innerHTML = avatar(c.user, "av av-sm")
    const labelAccount = () => {
      a.dataset.tip = `${esc(c.user.login)} · ${L("аккаунт и устройства", "account and devices")}`
    }
    labelAccount()
    onLanguageChange(labelAccount)
    start()
  } catch {
    firstError()
  }
}

function bindControls(){
  app.addEventListener("toggle", (e) => {
    const report = e.target.dataset.report
    if (!report || !e.target.isConnected) return
    if (e.target.open) {
      opened.add(report)
      scheduleLayout()
    } else opened.delete(report)
  }, true)
  $("#refresh").addEventListener("click", () => load({ quiet: true, force: true }))
  message.addEventListener("click", (e) => {
    const retry = e.target.closest("[data-retry-range]")
    if (!retry) return
    chooseRange(retry.dataset.retryRange)
    load({ force: true })
  })
  goalDialog.addEventListener("click", (e) => {
    const choice = e.target.closest("[data-hours]")
    if (choice) return updateGoal(Number(choice.dataset.hours))
    if (e.target.closest("[data-close-goal]")) goalDialog.close()
  })
  goalDialog.addEventListener("close", () => $("#kpi-goal")?.focus({ preventScroll: true }))
  app.addEventListener("click", (e) => {
    const button = e.target.closest("button")
    if (!button) return
    if (button.matches("[data-sessions]")) return setView("sessions", { drill: true })
    if (button.matches("[data-retry]")) return boot()
    if (button.matches("[data-show-history]")) {
      chooseRange("all_time")
      $("#ranges [aria-selected=true]").focus()
      return load()
    }
    if (button.matches(".dp-day")) return inspectDay(button)
    if (button.matches(".seg button")) return switchList(button)
    if (button.matches(".dash-tab")) return setView(button.dataset.view)
    if (button.matches(".rw[data-filter]")) {
      const { filter: field, key: value, label } = button.dataset
      filters = { sort: "recent", query: "", offset: 0, by: { field, value, label } }
      return setView("sessions", { drill: true })
    }
    if (button.matches("[data-clear-filter], [data-reset-sessions]")) {
      filters.by = null
      filters.offset = 0
      if (button.matches("[data-reset-sessions]")) filters.query = ""
      loadSessions()
      const search = $("#session-query")
      const tools = search.closest("details")
      if (tools) tools.open = true
      search.focus()
    }
    if (button.matches("[data-session-retry]")) loadSessions({ showPage: true })
    if (button.matches("[data-page]")) {
      if (sessionRequest || sessionTimer) return
      const offset = Number(button.closest(".session-pager").dataset.offset)
      filters.offset = Math.max(0, offset + (button.dataset.page === "next" ? PAGE_SIZE : -PAGE_SIZE))
      loadSessions({ showPage: true })
    }
  })
  app.addEventListener("submit", (e) => {
    if (!e.target.matches(".session-tools")) return
    e.preventDefault()
    loadSessions()
  })
  app.addEventListener("input", (e) => {
    if (e.target.id !== "session-query") return
    stopSessionRequest()
    filters.query = e.target.value
    filters.offset = 0
    sessionTimer = setTimeout(loadSessions, filters.query ? 240 : 0)
  })
  app.addEventListener("change", (e) => {
    if (e.target.id !== "session-sort") return
    filters.sort = e.target.value
    filters.offset = 0
    loadSessions()
  })
  document.addEventListener("keydown", (e) => {
    const group = e.target.closest("#ranges, .dash-nav, .seg, .dp-days")
    if (!group || !e.target.matches("button") || e.altKey || e.ctrlKey || e.metaKey) return
    const buttons = $$("button", group)
    const i = buttons.indexOf(e.target), n = buttons.length
    const index = { ArrowLeft: (i + n - 1) % n, ArrowUp: (i + n - 1) % n,
      ArrowRight: (i + 1) % n, ArrowDown: (i + 1) % n, Home: 0, End: n - 1 }[e.key]
    if (!Number.isInteger(index)) return
    e.preventDefault()
    buttons[index].focus()
    buttons[index].click()
  })
  addEventListener("popstate", () => {
    const next = new URLSearchParams(location.search).get("range")
    const changeRange = next !== range && RANGES.includes(next)
    setView(readView(), { push: false })
    if (changeRange) {
      chooseRange(next, false)
      load()
    }
  })
  let previousWidth = 0
  if (window.ResizeObserver) new ResizeObserver(([entry]) => {
    if (previousWidth === entry.contentRect.width) return
    previousWidth = entry.contentRect.width
    scheduleLayout()
  }).observe(app)
  else addEventListener("resize", scheduleLayout)
  document.fonts.ready.then(scheduleLayout)
  setInterval(liveTick, 1000)
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && last && Date.now() - last.at > REFRESH_MS) load({ quiet: true })
  })
}

onLanguageChange(() => {
  dashboardLabels()
  if (last) render(last, false, true)
  else if ($("[data-retry]", app)) firstError()
  else $(".loader", app)?.setAttribute("aria-label", L("Загрузка", "Loading"))
  if (!message.hidden) {
    const retry = $("[data-retry-range]", message)
    if (retry) showStatus(L("Обновить не удалось. Остались предыдущие данные.", "Update failed. Showing previous data."), retry.dataset.retryRange)
    else showStatus(L("Загружаю другой период…", "Loading selected period…"))
  }
})

initRipple()
hydrate()
initTheme()
initNav()
initTooltips()
bindControls()
boot()

