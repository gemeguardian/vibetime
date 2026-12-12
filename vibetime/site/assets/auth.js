// Browser session helpers: the session lives in an HttpOnly cookie, writes carry X-Requested-With.
import { esc, t, LOCALE } from "./common.js"

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || t(`Сервер ответил ${status}`, `Server returned ${status}`))
    this.status = status
    this.auth = status === 401
  }
}

export async function req(path, { method = "GET", body, raw = false } = {}) {
  const headers = { "X-Requested-With": "vibetime" }
  if (body !== undefined) headers["Content-Type"] = "application/json"
  const r = await fetch(path, { method, headers, credentials: "same-origin", body: body === undefined ? undefined : JSON.stringify(body) })
  if (raw) return r
  let data = null
  try { data = await r.json() } catch { /* empty */ }
  if (!r.ok) {
    const d = data?.detail
    throw new ApiError(r.status, typeof d === "string" ? d : d ? JSON.stringify(d) : "")
  }
  return data
}

export const authConfig = () => req("/auth/config")

export function toLogin(next = location.pathname + location.search) {
  location.replace("/login?next=" + encodeURIComponent(next))
}

/** Signed-in user (from the session cookie) or a redirect to /login. */
export async function requireUser() {
  const c = await authConfig()
  if (!c.user) {
    toLogin()
    return new Promise(() => {})   // the page is leaving
  }
  return c
}

export async function logout() {
  try { await req("/auth/logout", { method: "POST" }) } catch { /* ignore */ }
  location.assign("/login")
}

// GitHub sign-in replaced legacy keys. Drop the old value, never send it.
export function clearLegacyKey() {
  if (location.hash.includes("key=")) history.replaceState(null, "", location.pathname + location.search)
  localStorage.removeItem("vt-key")
}

export function avatar(user, cls = "av") {
  if (user?.avatar_url) return `<img class="${cls}" src="${esc(user.avatar_url)}" alt="" referrerpolicy="no-referrer">`
  const ch = (user?.login || "?")[0].toUpperCase()
  return `<span class="${cls} av-letter">${esc(ch)}</span>`
}

export const GITHUB = `<svg class="bi" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 .3a12 12 0 0 0-3.8 23.4c.6.1.8-.3.8-.6v-2.1c-3.3.7-4-1.6-4-1.6-.6-1.4-1.4-1.8-1.4-1.8-1-.7.1-.7.1-.7 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.8 1.3 3.5 1 .1-.8.4-1.3.7-1.6-2.7-.3-5.5-1.3-5.5-5.9 0-1.3.5-2.4 1.2-3.2-.1-.3-.5-1.5.1-3.2 0 0 1-.3 3.3 1.2a11.5 11.5 0 0 1 6 0C17.3 4.6 18.3 5 18.3 5c.7 1.7.3 2.9.1 3.2.8.8 1.2 1.9 1.2 3.2 0 4.6-2.8 5.6-5.5 5.9.4.4.8 1.1.8 2.2v3.3c0 .3.2.7.8.6A12 12 0 0 0 12 .3"/></svg>`

export function when(ms) {
  if (!ms) return "—"
  const s = (Date.now() - ms) / 1000
  if (s < 90) return t("только что", "just now")
  if (s < 3600) return t(`${Math.round(s / 60)} мин назад`, `${Math.round(s / 60)} min ago`)
  if (s < 86400) return t(`${Math.round(s / 3600)} ч назад`, `${Math.round(s / 3600)} h ago`)
  if (s < 86400 * 30) return t(`${Math.round(s / 86400)} дн назад`, `${Math.round(s / 86400)} d ago`)
  return new Date(ms).toLocaleDateString(LOCALE, { day: "numeric", month: "short", year: "numeric" })
}
