// Site language: ru | en. The saved choice wins, otherwise the browser / system language decides
// (Russian for ru/uk/be/kk, English for everything else). Static text in HTML carries its English
// version in data-en (innerHTML) and data-en-<attr> (attributes); scripts use t(ru, en).
const KEY = "vt-lang"
const RU_LIKE = ["ru", "uk", "be", "kk"]

function detect() {
  try {
    const saved = localStorage.getItem(KEY)
    if (saved === "ru" || saved === "en") return saved
  } catch {}
  const q = new URLSearchParams(location.search).get("lang")
  if (q === "ru" || q === "en") return q
  for (const l of navigator.languages?.length ? navigator.languages : [navigator.language || ""]) {
    const c = String(l).toLowerCase().slice(0, 2)
    if (RU_LIKE.includes(c)) return "ru"
    if (c) return "en"
  }
  return "en"
}

export let LANG = detect()
export let EN = LANG === "en"
export let LOCALE = EN ? "en-US" : "ru-RU"
/** Picks the string for the current language. */
export const t = (ru, en) => (EN ? en : ru)
/** Number with the right plural word: pn(3, ["день", "дня", "дней"], ["day", "days"]) -> "days". */
export function pw(n, ru, en) {
  n = Math.abs(Math.round(Number(n) || 0))
  if (EN) return n === 1 ? en[0] : en[1]
  const a = n % 100, b = a % 10
  if (a > 10 && a < 20) return ru[2]
  if (b > 1 && b < 5) return ru[1]
  if (b === 1) return ru[0]
  return ru[2]
}

const ATTRS = ["aria-label", "placeholder", "title", "content", "data-tip", "alt"]
// Keep the original HTML, including any icon placeholders, before first hydration.
const originals = new WeakMap()
function original(el, key, value) {
  if (!originals.has(el)) originals.set(el, {})
  const ru = originals.get(el)
  if (!(key in ru)) ru[key] = value
  return ru[key]
}

export function applyLang(root = document) {
  document.documentElement.lang = LANG
  for (const el of root.querySelectorAll("[data-en]")) {
    const html = t(original(el, "html", el.innerHTML), el.dataset.en)
    if (el.innerHTML !== html) el.innerHTML = html
  }
  for (const attr of ATTRS) {
    for (const el of root.querySelectorAll(`[data-en-${attr}]`)) {
      const ru = original(el, attr, el.getAttribute(attr))
      const text = t(ru, el.getAttribute(`data-en-${attr}`))
      if (text == null) el.removeAttribute(attr)
      else el.setAttribute(attr, text)
    }
  }
}

/** Repaint dynamic strings from current state, without navigating or fetching data. */
export function onLanguageChange(update) {
  document.addEventListener("vt-language", update)
}

// An old URL fragment may no longer describe what the reader is looking at.
// Use the visible section instead, compensating for line wraps above it.
function viewportAnchor() {
  const edge = (document.querySelector(".nav")?.getBoundingClientRect().bottom || 0) + 32
  let anchor
  for (const el of document.querySelectorAll("main section[id], main [role=tabpanel][id], .faq details")) {
    const {top, bottom} = el.getBoundingClientRect()
    if (top <= edge && bottom > 0) anchor = {el, top}
  }
  return anchor
}

export function setLang(lang) {
  if (lang === LANG || (lang !== "ru" && lang !== "en")) return
  const y = scrollY
  const anchor = y && viewportAnchor()
  try { localStorage.setItem(KEY, lang) } catch {}
  LANG = lang
  EN = lang === "en"
  LOCALE = EN ? "en-US" : "ru-RU"
  applyLang()
  initLang()
  document.dispatchEvent(new Event("vt-language"))
  const same = anchor && (anchor.el.isConnected ? anchor.el : document.getElementById(anchor.el.id))
  const top = same ? scrollY + same.getBoundingClientRect().top - anchor.top : y
  window.scrollTo({top, behavior: "instant"})
}

/** Buttons with data-lang-toggle switch between RU and EN. */
export function initLang() {
  for (const b of document.querySelectorAll("[data-lang-toggle]")) {
    b.textContent = EN ? "RU" : "EN"
    const label = EN ? "Переключить на русский" : "Switch to English"
    b.setAttribute("aria-label", label)
    b.dataset.tip = label
    if (b.dataset.langReady) continue
    b.dataset.langReady = "1"
    b.addEventListener("click", () => setLang(EN ? "ru" : "en"))
  }
}

applyLang()
