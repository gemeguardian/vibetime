// Account: profile, machines (device tokens), API keys, MCP / chat apps, browser logins, export & delete.
import { $, $$, esc, icon, hydrate, initTheme, initTooltips, initRipple, toast, copy, copyIcons } from "./common.js"
import { GITHUB, avatar, logout, req, requireUser, when } from "./auth.js"
import { t as L, onLanguageChange } from "./i18n.js"

const app = $("#app")
const OS = { linux: "Linux", darwin: "macOS", windows: "Windows" }
let cfg, me, toks, logins

const panel = (id, ic, title, body, aside = "") => `
  <section class="card panel acc-panel" id="${id}">
    <div class="panel-h"><h2>${icon(ic)}${esc(title)}</h2>${aside}</div>
    ${body}
  </section>`

const codeLine = (text, label = "") => `
  <div class="code-line">${label ? `<span class="cl-label">${esc(label)}</span>` : ""}<code>${esc(text)}</code>
    <button class="btn btn-ghost btn-icon copy" data-copy="${esc(text)}" aria-label="${L("Копировать", "Copy")}" data-tip="${L("Копировать", "Copy")}">${copyIcons()}</button></div>`

const emptyRow = (text) => `<div class="acc-empty">${esc(text)}</div>`

function row({ ic, title, sub = "", id, current = false, action = L("Отключить", "Disconnect") }) {
  return `<div class="acc-row">
    <span class="acc-ic">${icon(ic)}</span>
    <div class="acc-main"><div class="acc-title">${title}${current ? ` <span class="tag">${L("этот", "this one")}</span>` : ""}</div><div class="acc-sub">${sub}</div></div>
    ${id != null ? `<button class="btn btn-ghost small danger" data-revoke="${id}">${esc(action)}</button>` : ""}
  </div>`
}

const used = (t) => (t.last_used_at ? L(`активен ${when(t.last_used_at)}${t.last_ip ? " · " + esc(t.last_ip) : ""}`, `active ${when(t.last_used_at)}${t.last_ip ? " · " + esc(t.last_ip) : ""}`) : L("ещё не использовался", "not used yet"))

function uaName(ua = "") {
  const b = /Edg\//.test(ua) ? "Edge" : /OPR\//.test(ua) ? "Opera" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : L("Браузер", "Browser")
  const o = /Windows/.test(ua) ? "Windows" : /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS" : /Mac OS X/.test(ua) ? "macOS" : /Linux/.test(ua) ? "Linux" : ""
  return o ? `${b} · ${o}` : b
}

/* ------------------------------------------------------------------ sections */
function profileHTML() {
  const u = me.user
  const tzs = Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : []
  const gh = u.github
    ? `<span class="tag">${GITHUB} GitHub</span>`
    : cfg.github ? `<a class="btn btn-tonal small" href="/auth/github?next=/account">${GITHUB} ${L("Привязать GitHub", "Link GitHub")}</a>` : ""
  const devSub = (t) => [esc(OS[t.meta.os] || t.meta.os || ""), t.meta.version ? "v" + esc(t.meta.version) : "", used(t)].filter(Boolean).join(" · ")
  return `<section class="card acc-hero">
    ${avatar(u, "av av-lg")}
    <div class="acc-who">
      <h1 class="h2">${esc(u.name || u.login)}</h1>
      <div class="muted">@${esc(u.login)}${me.owner ? ` · <span class="tag">${L("владелец сервера", "server owner")}</span>` : ""} ${gh}</div>
    </div>
    <button class="btn btn-outline" id="logout">${icon("log-out")} ${L("Выйти", "Sign out")}</button>
  </section>
  <div class="acc-grid">
  ${panel("p-settings", "clock", L("Настройки", "Settings"), `
    <form class="acc-form" id="tz-form">
      <label class="lbl" for="tz">${L("Часовой пояс (границы дней и недель)", "Time zone (day and week boundaries)")}</label>
      <div class="inline"><label class="field"><input id="tz" list="tzs" value="${esc(me.timezone)}" spellcheck="false"></label>
      <button class="btn btn-tonal" type="submit">${L("Сохранить", "Save")}</button></div>
      <datalist id="tzs">${tzs.map((z) => `<option value="${esc(z)}">`).join("")}</datalist>
    </form>
    <label class="switch-row"><input type="checkbox" id="public" ${u.public ? "checked" : ""}>
      <span><b>${L("Публичный профиль", "Public profile")}</b><br><span class="muted">${L("время, агенты, модели и языки — без проектов, машин и сессий", "time, agents, models and languages, without projects, machines and sessions")}</span></span></label>
    <div id="public-box" ${u.public ? "" : "hidden"}>
      ${codeLine(me.profile_url, L("Профиль", "Profile"))}
      ${codeLine(`![vibecoded](${me.badge_url})`, L("Бейдж", "Badge"))}
      <img class="badge-prev" ${u.public ? `src="${esc(me.badge_url)}"` : ""} alt="">
    </div>`)}
  ${panel("p-devices", "laptop", L("Машины", "Machines"), `
    <div class="acc-list">${toks.devices.map((t) => row({
      ic: t.meta.os === "windows" ? "monitor" : "laptop", id: t.id, title: esc(t.name || L("без имени", "unnamed")), sub: devSub(t),
    })).join("") || emptyRow(L("Пока ни одной машины с собственным токеном.", "No machines with their own token yet."))}</div>
    <div class="acc-cta">
      <button class="btn btn-primary" id="enroll">${icon("plus")} ${L("Подключить машину", "Connect a machine")}</button>
      <span class="muted small-t">${L("или <code>vibetime login</code> на машине, где клиент уже стоит", "or <code>vibetime login</code> on a machine that already has the client")}</span>
    </div>
    <div id="enroll-box" hidden></div>
    `,
    `<span class="aside">${toks.devices.length || ""}</span>`)}
  ${panel("p-mcp", "plug", L("Чаты и MCP", "Chats and MCP"), `
    <p class="muted small-t">${L("Claude, ChatGPT и другие чаты: добавь коннектор с этим адресом и войди аккаунтом — ключ не нужен.", "Claude, ChatGPT and other chats: add a connector with this URL and sign in with your account, no key needed.")}</p>
    ${codeLine(location.origin + "/mcp", "MCP")}
    <div class="acc-list">${toks.apps.map((t) => row({
      ic: "puzzle", id: t.id, title: esc(t.name || L("Приложение", "App")), sub: L(`подключено ${when(t.created_at)} · ${used(t)}`, `connected ${when(t.created_at)} · ${used(t)}`),
    })).join("")}${toks.mcp.map((t) => row({
      ic: "key-round", id: t.id, title: esc(t.name || L("MCP-ключ", "MCP key")), sub: `${esc(t.hint)} · ${used(t)}`, action: L("Удалить", "Delete"),
    })).join("")}</div>
    <div class="acc-cta"><button class="btn btn-tonal" id="new-mcp">${icon("plus")} ${L("MCP-ключ для клиента без входа", "MCP key for a client without sign-in")}</button></div>
    <div id="mcp-box" hidden></div>`)}
  ${panel("p-keys", "key-round", L("API-ключи", "API keys"), `
    <p class="muted small-t">${L("Для виджетов, ботов и скриптов: <code>Authorization: Bearer &lt;ключ&gt;</code>, документация — <a href=\"/docs\">/docs</a>.", "For widgets, bots and scripts: <code>Authorization: Bearer &lt;key&gt;</code>, docs: <a href=\"/docs\">/docs</a>.")}</p>
    <div class="acc-list">${toks.keys.map((t) => row({
      ic: "key-round", id: t.id, title: esc(t.name || L("API-ключ", "API key")), action: L("Удалить", "Delete"),
      sub: `${esc(t.hint)} · ${t.scopes.includes("ingest") ? L("чтение и запись", "read and write") : L("только чтение", "read only")} · ${used(t)}`,
    })).join("") || emptyRow(L("Ключей нет.", "No keys."))}</div>
    <form class="acc-form inline" id="key-form">
      <label class="field"><input id="key-name" placeholder="${L("Название, например «виджет»", "Name, e.g. “widget”")}" maxlength="80"></label>
      <label class="chk"><input type="checkbox" id="key-ingest">${L(" запись</label>", " write</label>")}
      <button class="btn btn-tonal" type="submit">${icon("plus")} ${L("Создать", "Create")}</button>
    </form>
    <div id="key-box" hidden></div>`)}
  ${panel("p-logins", "lock", L("Входы в браузере", "Browser sign-ins"), `
    <div class="acc-list">${logins.map((s) => row({
      ic: "lock", id: s.current ? null : s.id, current: s.current, action: L("Завершить", "End"),
      title: esc(uaName(s.ua)), sub: `${s.method === "key" ? L("ключом", "with a key") : L("через GitHub", "with GitHub")} · ${when(s.last_seen_at)}${s.ip ? " · " + esc(s.ip) : ""}`,
    })).join("")}</div>
    ${logins.length > 1 ? `<div class="acc-cta"><button class="btn btn-ghost" id="end-others">${L("Завершить все остальные", "End all others")}</button></div>` : ""}`)}
  ${panel("p-data", "database", L("Данные", "Data"), `
    <p class="muted small-t">${L("Вся активность аккаунта — одним файлом SQLite.", "All account activity in one SQLite file.")}</p>
    <div class="acc-cta"><a class="btn btn-tonal" href="/api/v1/account/export" download>${icon("download")} ${L("Скачать данные", "Download data")}</a>
    ${me.owner ? "" : `<button class="btn btn-ghost danger" id="delete">${icon("close")} ${L("Удалить аккаунт", "Delete account")}</button>`}</div>`)}
  </div>`
}

// Only labels are translated. One-time values stay in their original DOM
// nodes, never copied into locale storage or re-requested on a toggle.
const captions = new WeakMap()
function localizeBox(box) {
  const { title, labels, note } = captions.get(box)
  $(".secret-h span", box).textContent = L(...title)
  $(".secret p", box).textContent = L(...note)
  $$(".cl-label", box).forEach((el, i) => { el.textContent = L(labels[i][0], labels[i][1] || labels[i][0]) })
  for (const button of $$("[data-copy]", box)) {
    button.dataset.tip = L("Копировать", "Copy")
    button.setAttribute("aria-label", button.dataset.tip)
  }
}

function secretBox(box, title, lines, note = ["Показывается один раз — скопируй сейчас.", "Shown only once: copy it now."]) {
  box.hidden = false
  box.innerHTML = `<div class="secret"><div class="secret-h">${icon("shield-check")} <span></span></div>
    ${lines.map(([, text]) => codeLine(text, " ")).join("")}<p class="muted small-t"></p></div>`
  captions.set(box, { title, labels: lines.map(([label]) => label), note })
  localizeBox(box)
}

/* ------------------------------------------------------------------ flow */
async function load() {
  ;[me, toks, logins] = await Promise.all([req("/api/v1/me"), req("/api/v1/account/tokens"), req("/api/v1/account/logins").then((r) => r.data)])
  app.innerHTML = profileHTML()
  hydrate(app)
  bind()
}

function relabelAccount() {
  if (!me) return
  const next = document.createElement("template")
  next.innerHTML = profileHTML()
  const find = id => $(id, next.content)
  // Preserve drafts, in-flight actions and the actual visibility of the badge.
  for (const id of ["#tz", "#key-name"]) find(id).value = $(id).value
  for (const id of ["#public", "#key-ingest"]) find(id).checked = $(id).checked
  for (const id of ["#enroll", "#new-mcp"]) find(id).disabled = $(id).disabled
  find("#public-box").hidden = $("#public-box").hidden
  find(".badge-prev").replaceWith($(".badge-prev"))
  for (const box of $$("#enroll-box, #mcp-box, #key-box")) {
    if (!captions.has(box)) continue
    localizeBox(box)
    find("#" + box.id).replaceWith(box)
  }
  app.replaceChildren(next.content)
  hydrate(app)
  bind()
}

function bind() {
  $("#logout").addEventListener("click", logout)
  $("#tz-form").addEventListener("submit", async (e) => {
    e.preventDefault()
    try {
      await req("/api/v1/me", { method: "PATCH", body: { timezone: $("#tz").value.trim() } })
      toast(L("Часовой пояс сохранён", "Time zone saved"))
    } catch {
      toast(L("Неизвестный часовой пояс", "Unknown time zone"), "close")
    }
  })
  $("#public").addEventListener("change", async (e) => {
    const on = e.target.checked
    await req("/api/v1/me", { method: "PATCH", body: { public: on } })
    $("#public-box").hidden = !on
    if (on) $(".badge-prev").src = me.badge_url + "&t=" + Date.now()
    toast(on ? L("Профиль открыт", "Profile is public") : L("Профиль скрыт", "Profile is hidden"))
  })
  $("#enroll").addEventListener("click", async (e) => {
    e.currentTarget.disabled = true
    const r = await req("/api/v1/account/enroll", { method: "POST" })
    secretBox($("#enroll-box"), ["Команда установки (код одноразовый, 1 час)", "Install command (one-time code, 1 hour)"], [[["Linux / macOS"], r.unix], [["Windows"], r.windows]],
      ["Запусти на нужной машине: клиент установится, получит свой токен и появится в списке.", "Run it on the machine: the client installs, gets its own token and shows up in the list."])
  })
  $("#new-mcp").addEventListener("click", async (e) => {
    e.currentTarget.disabled = true
    const r = await req("/api/v1/account/tokens", { method: "POST", body: { kind: "mcp", name: L("MCP-ключ", "MCP key") } })
    secretBox($("#mcp-box"), ["MCP-ключ", "MCP key"], [[["URL с ключом", "URL with the key"], r.mcp_url_with_key], [["или заголовок", "or the header"], "Authorization: Bearer " + r.token]])
  })
  $("#key-form").addEventListener("submit", async (e) => {
    e.preventDefault()
    const r = await req("/api/v1/account/tokens", { method: "POST", body: {
      kind: "api", name: $("#key-name").value.trim() || L("API-ключ", "API key"), scopes: $("#key-ingest").checked ? ["read", "ingest"] : ["read"] } })
    secretBox($("#key-box"), [`Ключ «${r.name}»`, `Key “${r.name}”`], [[["Ключ", "Key"], r.token]])
  })
  $("#end-others")?.addEventListener("click", async () => {
    await req("/api/v1/account/logins", { method: "DELETE" })
    toast(L("Остальные входы завершены", "Other sign-ins ended"))
    load()
  })
  $("#delete")?.addEventListener("click", async () => {
    const login = prompt(L(`Аккаунт, все токены и вся статистика будут удалены без возможности восстановления.\nДля подтверждения введи логин: ${me.user.login}`, `The account, all tokens and all stats will be deleted permanently.\nTo confirm, type the login: ${me.user.login}`))
    if (!login) return
    try {
      await req("/api/v1/account", { method: "DELETE", body: { confirm: login } })
      location.assign("/")
    } catch {
      toast(L("Логин не совпал", "The login does not match"), "close")
    }
  })
  for (const b of $$("[data-revoke]", app)) {
    b.addEventListener("click", async () => {
      const inLogins = b.closest("#p-logins")
      if (!inLogins && !confirm(L("Отозвать доступ? Токен перестанет работать сразу.", "Revoke access? The token stops working right away."))) return
      await req(inLogins ? `/api/v1/account/logins/${b.dataset.revoke}` : `/api/v1/account/tokens/${b.dataset.revoke}`, { method: "DELETE" })
      toast(inLogins ? L("Вход завершён", "Signed out there") : L("Доступ отозван", "Access revoked"))
      load()
    })
  }
}

app.addEventListener("click", (e) => {
  const b = e.target.closest("[data-copy]")
  if (b) copy(b.dataset.copy, b)
})

hydrate()
initTheme()
initTooltips()
initRipple()
;(async () => {
  cfg = await requireUser()
  try {
    await load()
    onLanguageChange(relabelAccount)
  } catch (er) {
    const drawError = () => {
      app.innerHTML = `<section class="card panel" style="margin-top:40px"><p>${L(`Не удалось загрузить: ${esc(er.message)}`, `Could not load: ${esc(er.message)}`)}</p></section>`
    }
    drawError()
    onLanguageChange(drawError)
  }
})()
