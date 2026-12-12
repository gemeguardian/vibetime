// Sign-in with GitHub.
import { $, esc, t, onLanguageChange, hydrate, initTheme, initTooltips, initRipple } from "./common.js"
import { GITHUB, authConfig, clearLegacyKey } from "./auth.js"

const app = $("#app")
const params = new URLSearchParams(location.search)
const raw = params.get("next") || "/dashboard"
const next = raw.startsWith("/") && !raw.startsWith("//") ? raw : "/dashboard"

function render(cfg) {
  const gh = cfg.github
    ? `<a class="btn btn-primary gh" href="/auth/github?next=${encodeURIComponent(next)}">${GITHUB} ${t("Войти через GitHub", "Sign in with GitHub")}</a>`
    : ""
  const sub = cfg.github
    ? (cfg.signup === "open" ? t("Аккаунт создастся при первом входе.", "An account is created on the first sign-in.") : t("Вход по приглашению владельца сервера.", "Sign-in is by invitation of the server owner."))
    : t("Вход через GitHub пока не настроен.", "Sign-in with GitHub is not set up yet.")
  app.innerHTML = `
    <section class="gate card">
      <div class="gate-mark"><span class="logo" data-logo></span></div>
      <h1 class="h2">${t("Вход", "Sign in")}</h1>
      <p class="muted">${esc(sub)}</p>
      <div class="login-actions">${gh}</div>
      <p class="err" id="err">${params.get("error") ? esc(params.get("error")) : ""}</p>
    </section>`
  hydrate(app)
}

hydrate()
initTheme()
initTooltips()
initRipple()
;(async () => {
  clearLegacyKey()
  const cfg = await authConfig()
  if (cfg.user) return location.replace(next)
  render(cfg)
  onLanguageChange(() => render(cfg))
})()
