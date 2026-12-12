// `vibetime login` confirmation: the terminal shows a code, this page links the machine to the account.
import { $, esc, t, onLanguageChange, icon, hydrate, initTheme, initTooltips, initRipple } from "./common.js"
import { avatar, req, requireUser } from "./auth.js"

const app = $("#app")
const OS = { linux: "Linux", darwin: "macOS", windows: "Windows" }
let user, redraw
onLanguageChange(() => redraw?.())

function card(inner) {
  app.innerHTML = `<section class="gate card"><div class="gate-mark"><span class="logo" data-logo></span></div>${inner}</section>`
  hydrate(app)
}

function askCode(err, existingInput) {
  // Reuse an in-progress input. The locale switch must not submit, refocus
  // or persist the device code, even while the check is pending.
  redraw = () => askCode(err, $("#code"))
  card(`<h1 class="h2">${t("Подключить машину", "Connect a machine")}</h1>
    <p class="muted">${t("Введи код, который показала команда", "Enter the code shown by")} <code>vibetime login</code>.</p>
    <form id="code-form">
      <label class="field"><span data-i="key-round"></span><input id="code" placeholder="XXXX-XXXX" autocomplete="one-time-code" autocapitalize="characters" spellcheck="false" maxlength="9" required></label>
      <button class="btn btn-primary" type="submit">${t("Далее", "Next")} <span data-i="arrow-right" class="arrow"></span></button>
    </form>
    <p class="err">${err ? esc(t(...err)) : ""}</p>`)
  if (existingInput) $("#code").replaceWith(existingInput)
  else {
    if (err) $(".gate").classList.add("shake")
    $("#code").focus()
  }
  $("#code-form").addEventListener("submit", (e) => {
    e.preventDefault()
    check($("#code").value)
  })
}

async function check(code) {
  let d
  try {
    d = await req("/api/v1/device/info?code=" + encodeURIComponent(code))
  } catch {
    return askCode(["Код неверный или устарел — запусти vibetime login ещё раз", "The code is wrong or expired: run vibetime login again"])
  }
  confirmMachine(d)
}

function confirmMachine(d, pending = false) {
  redraw = () => confirmMachine(d, $("#yes").disabled)
  const what = [OS[d.os] || d.os, d.version && "vibetime " + d.version, d.ip].filter(Boolean).map(esc).join(" · ")
  card(`<h1 class="h2">${t(`Подключить «${esc(d.machine || "машину")}»?`, `Connect “${esc(d.machine || "this machine")}”?`)}</h1>
    <p class="muted">${what}</p>
    <div class="device-code">${esc(d.user_code)}</div>
    <p class="muted">${t("Убедись, что в терминале тот же код. Машина сможет отправлять активность и читать статистику аккаунта.", "Make sure the terminal shows the same code. The machine will be able to send activity and read the account stats.")}</p>
    <div class="who">${avatar(user, "av av-sm")}<span>${esc(user.login)}</span></div>
    <div class="login-actions">
      <button class="btn btn-primary" id="yes">${icon("check")} ${t("Подключить", "Connect")}</button>
      <button class="btn btn-tonal" id="no">${t("Отмена", "Cancel")}</button>
    </div>`)
  const decide = async (approve) => {
    $("#yes").disabled = $("#no").disabled = true
    try {
      await req("/api/v1/device/approve", { method: "POST", body: { code: d.user_code, approve } })
    } catch {
      return askCode(["Код устарел — запусти vibetime login ещё раз", "The code expired: run vibetime login again"])
    }
    history.replaceState(null, "", "/activate")
    showResult(d.machine, approve)
  }
  $("#yes").disabled = $("#no").disabled = pending
  $("#yes").addEventListener("click", () => decide(true))
  $("#no").addEventListener("click", () => decide(false))
}

function showResult(machine, approve) {
  redraw = () => card(approve
      ? t(`<h1 class="h2">Готово</h1><p class="muted">«${esc(machine || "Машина")}» подключена — можно вернуться в терминал.</p><a class="btn btn-tonal" href="/account">Мои машины</a>`,
        `<h1 class="h2">Done</h1><p class="muted">“${esc(machine || "The machine")}” is connected: you can go back to the terminal.</p><a class="btn btn-tonal" href="/account">My machines</a>`)
      : t(`<h1 class="h2">Отменено</h1><p class="muted">Машина не получит доступ.</p>`, `<h1 class="h2">Cancelled</h1><p class="muted">The machine gets no access.</p>`))
  redraw()
}

hydrate()
initTheme()
initTooltips()
initRipple()
;(async () => {
  user = (await requireUser()).user
  const code = new URLSearchParams(location.search).get("code")
  code ? check(code) : askCode()
})()
