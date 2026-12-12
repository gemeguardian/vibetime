// Public profile /u/<login>: time, streak, the year heatmap, agents / models / languages and AI work (no projects).
import {
  $, esc, icon, agentIcon, modelIcon, langIcon, hydrate, initTheme, initNav, initTooltips, initRipple, durText, durShort, durHTML,
  modelName, rows, workPanel, num, MONTHS_SHORT, WEEKDAYS, dayLabel, parseDay,
} from "./common.js"
import { avatar } from "./auth.js"
import { LANG, pw, t, onLanguageChange } from "./i18n.js"

const DAYS_RU = ["день", "дня", "дней"], DAYS_EN = ["day", "days"]

const app = $("#app")
const login = decodeURIComponent(location.pathname.split("/")[2] || "")
const q = (path, params = {}) => fetch(`/api/v1/${path}?` + new URLSearchParams({ user: login, ...params })).then((r) => {
  if (!r.ok) throw Object.assign(new Error(String(r.status)), { status: r.status })
  return r.json()
})

// anti-abuse marks from /api/v1/profile (the numbers themselves are never changed)
function flagLines(reasons) {
  const FLAG_TEXT = {
    marathon: t("16+ ч в день несколько дней подряд", "16+ h a day, several days in a row"),
    robotic: t("ровные интервалы, как у скрипта", "even intervals, like a script"),
    sparse: t("часы работы ИИ почти без событий", "hours of AI time, almost no events"),
    empty: t("без инструментов, токенов и правок", "no tool calls, tokens or edits"),
  }
  return reasons.map((r) => `<span class="tip-warn">${icon("warning")}${esc(FLAG_TEXT[r] || r)}</span>`).join("")
}

function flagNote(flags) {
  if (!flags?.length) return ""
  const n = flags.length, one = n % 10 === 1 && n % 100 !== 11
  const label = t(`${n} ${pw(n, DAYS_RU, DAYS_EN)} ${one ? "выглядит" : "выглядят"} необычно`,
    `${n} ${pw(n, DAYS_RU, DAYS_EN)} ${n === 1 ? "looks" : "look"} unusual`)
  const tip = `<b>${t("Похоже на накрутку, а не на работу", "Looks farmed rather than worked")}</b>` +
    flagLines([...new Set(flags.flatMap((f) => f.reasons))]) +
    `<span class="tip-line">${t("Такие дни обведены на календаре.", "These days are outlined below.")}</span>` +
    `<span class="tip-line">${t("Время в профиле не меняется.", "The time shown is not changed.")}</span>`
  return `<span class="aside flag-note" tabindex="0" data-tip="${esc(tip)}">${icon("warning")}${label}</span>`
}

function heat(cal, flagged = new Map()) {
  const cells = cal.data || []
  if (!cells.length) return ""
  const off = (parseDay(cells[0].date).getDay() + 6) % 7
  let html = '<i class="e"></i>'.repeat(off), lastM = -1
  const months = []
  cells.forEach((c, i) => {
    const col = Math.floor((off + i) / 7), dt = parseDay(c.date)
    if (dt.getMonth() !== lastM && dt.getDate() <= 7) { months.push([col, MONTHS_SHORT[dt.getMonth()]]); lastM = dt.getMonth() }
    const fl = flagged.get(c.date)
    const tip = `<b>${c.total_seconds ? durText(c.total_seconds) : t("ничего", "nothing")}</b><span>${dayLabel(c.date)} ${dt.getFullYear()}, ${WEEKDAYS[(dt.getDay() + 6) % 7]}</span>` +
      (fl ? flagLines(fl) : "")
    html += `<i data-l="${c.level || 0}"${fl ? ' data-f="1"' : ""} data-tip="${esc(tip)}"></i>`
  })
  const cols = Math.ceil((off + cells.length) / 7)
  const mHtml = months.map(([col, name], i) => {
    const next = months[i + 1]?.[0] ?? cols
    return next - col >= 3 ? `<span style="grid-column:${col + 1} / span ${next - col}">${name}</span>` : ""
  }).join("")
  return `<div class="heat-scroll"><div class="heat" data-cols="${cols}">
    <span></span><div class="months" style="grid-template-columns:repeat(${cols}, var(--c))">${mHtml}</div>
    <div class="wd"><span>${WEEKDAYS[0]}</span><span></span><span>${WEEKDAYS[2]}</span><span></span><span>${WEEKDAYS[4]}</span><span></span><span></span></div>
    <div class="cells">${html}</div></div></div>`
}

function fit() {
  const hs = $(".heat-scroll"), h = $(".heat")
  if (!hs || !h) return
  const c = Math.max(9, Math.min(16, Math.floor((hs.clientWidth - 30) / (Number(h.dataset.cols) || 53) - 3)))
  h.style.setProperty("--c", c + "px")
  hs.scrollLeft = hs.scrollWidth
}

// private agents (the server's own integrations) come as one "private" row: their time counts, the names stay hidden
const agentName = (x) => (x.name === "private" ? t("Скрытые агенты", "Hidden agents") : x.label || x.name)
const agentIco = (x) => (x.name === "private" ? `<span class="ico">${icon("bot")}</span>` : agentIcon(x.name, x.label))

const LISTS = {
  agents: [() => t("Агенты", "Agents"), (m) => rows(m.agents, agentIco, agentName)],
  models: [() => t("Модели", "Models"), (m) => rows(m.models, (x) => modelIcon(x.name), modelName)],
  languages: [() => t("Языки", "Languages"), (m) => rows(m.languages, (x) => langIcon(x.name))],
}
const picked = () => (LISTS[localStorage.getItem("vt-tab-pub")] ? localStorage.getItem("vt-tab-pub") : "agents")

const kc = (label, value, sub, extra = "") => `<div class="kc"><div class="kl">${label}${extra}</div><div class="kn">${value}</div><div class="kx"></div><div class="ks">${sub}</div></div>`
const sinceLabel = (ms) => {
  if (!ms) return ""
  const d = new Date(ms)
  // "с октября 2026": Russian needs the genitive month, which only the day-month format gives
  return LANG === "en" ? d.toLocaleDateString("en-US", { month: "long", year: "numeric" })
    : d.toLocaleDateString("ru-RU", { day: "numeric", month: "long", year: "numeric" }).replace(/^\d+\s+/, "").replace(/\s*г\.?$/, "")
}

async function main() {
  let p
  try {
    p = await fetch("/api/v1/profile/" + encodeURIComponent(login)).then((r) => (r.ok ? r.json() : Promise.reject(r)))
  } catch {
    const draw = () => {
      app.innerHTML = `<section class="gate card"><div class="gate-mark"><span class="logo" data-logo></span></div>
      <h1 class="h2">${t("Профиль скрыт", "Profile is private")}</h1><p class="muted">${t(`У @${esc(login)} нет публичного профиля.`, `@${esc(login)} has no public profile.`)}</p></section>`
      hydrate(app)
    }
    onLanguageChange(draw)
    return draw()
  }
  const [m, all, cal, st] = await Promise.all([
    q("stats", { range: "last_30_days", limit: 8, lang: LANG }), q("stats", { range: "all_time", limit: 1, lang: LANG }),
    q("calendar", { range: "last_year" }), q("streaks"),
  ])
  data = m
  const draw = () => render(p, m, all, cal, st)
  onLanguageChange(draw)
  draw()
}

function render(p, m, all, cal, st) {
  document.title = `${p.name || p.login} · vibetime`
  const D30 = t("30 дней", "30 days")
  // the first day with data (an account can be created after its history was imported)
  const since = sinceLabel(all.start ? parseDay(all.start).getTime() : p.since)
  const cur = picked()
  const seg = Object.entries(LISTS).map(([k, [name]]) => `<button role="tab" data-k="${k}" aria-selected="${k === cur}">${name()}</button>`).join("")
  const streakSub = st.current && st.current >= st.longest
    ? `${icon("sparkles")}<b>${t("это рекорд!", "a new record!")}</b>`
    : `${t("рекорд: ", "record: ")}<b>${st.longest || 0}</b> ${pw(st.longest || 0, DAYS_RU, DAYS_EN)}`
  const flagged = new Map((p.flags || []).map((f) => [f.date, f.reasons]))
  app.innerHTML = `
    <div class="pub-hero">
      ${avatar(p, "av av-lg")}
      <div class="pub-who"><h1>${esc(p.name || p.login)}</h1>
        <div class="pub-sub"><span>@${esc(p.login)}</span>${since ? `<i></i><span>${t(`вайбкодит с ${since}`, `vibecoding since ${since}`)}</span>` : ""}</div></div>
    </div>
    <div class="grid">
      <section class="card kstrip c12">
        ${kc(t("За 30 дней", "Last 30 days"), durHTML(m.total_seconds || 0), t(`<b>${durShort(m.daily_average?.total_seconds || 0)}</b> в день`, `<b>${durShort(m.daily_average?.total_seconds || 0)}</b> a day`))}
        ${kc(t("Всего", "All time"), durHTML(all.total_seconds || 0), `<b>${num(all.active_days)}</b> ${pw(all.active_days || 0, ["активный день", "активных дня", "активных дней"], ["active day", "active days"])}`)}
        ${kc(t("Стрик", "Streak"), `${st.current || 0}<span class="u"> ${pw(st.current || 0, DAYS_RU, DAYS_EN)}</span>`, streakSub, st.current ? icon("flame", "fl") : "")}
        ${kc(t("Лучший день", "Best day"), m.best_day ? durHTML(m.best_day.total_seconds) : "—", m.best_day ? dayLabel(m.best_day.date) : t("за 30 дней", "in 30 days"))}
      </section>
      <section class="card panel c12"><div class="panel-h"><h2>${t("Год вайбкодинга", "Year of vibecoding")}</h2>${flagNote(p.flags) || `<span class="aside"><span class="heat-legend">${t("меньше", "less")}<i></i><i></i><i></i><i></i><i></i>${t("больше", "more")}</span></span>`}</div>${heat(cal, flagged)}</section>
      <section class="card panel c7 tabbed"><div class="panel-h"><div class="seg" role="tablist">${seg}</div><span class="aside">${D30}</span></div><div class="tb">${LISTS[cur][1](m)}</div></section>
      <section class="card panel c5 work"><div class="panel-h"><h2>${t("Работа ИИ", "AI work")}</h2><span class="aside">${D30}</span></div>${workPanel(m)}</section>
    </div>
    <p class="pub-foot">${t("Считается только время, когда работает ИИ.", "Only the time the AI works counts.")} <a href="/">${t("Сделать такой же профиль", "Get a profile like this")}</a></p>`
  hydrate(app)
  fit()
}

let data = null
app.addEventListener("click", (e) => {
  const b = e.target.closest(".seg button")
  if (!b || !data || b.getAttribute("aria-selected") === "true") return
  localStorage.setItem("vt-tab-pub", b.dataset.k)
  for (const x of b.parentElement.children) x.setAttribute("aria-selected", x === b)
  b.closest(".tabbed").querySelector(".tb").innerHTML = LISTS[b.dataset.k][1](data)
})

hydrate()
initTheme()
initNav()
initTooltips()
initRipple()
addEventListener("resize", fit)
main()
