// Builds the generated site assets: icons.js (only the icons the site uses), tokens.css (Material 3
// colour scheme from the brand seed) and the fonts (Roboto Flex, Geist Mono).
import fs from "node:fs"
import path from "node:path"
import * as mcu from "@material/material-color-utilities"

const OUT = path.resolve("../vibetime/site/assets")
const nm = (...p) => path.join("node_modules", ...p)

// UI keys used in HTML and JS -> outlined Material Symbols Rounded.
const UI = {
  "arrow-right": "arrow_forward", bot: "smart_toy", calendar: "calendar_today",
  check: "check", "chevron-down": "keyboard_arrow_down", clock: "schedule", coins: "token",
  copy: "content_copy", database: "database", download: "download", flame: "local_fire_department",
  folder: "folder", "key-round": "key", laptop: "laptop_mac", layers: "layers", "layout-dashboard": "dashboard",
  lock: "lock", "log-out": "logout", monitor: "brightness_auto", moon: "dark_mode", "moon-star": "bedtime",
  plug: "power", plus: "add", puzzle: "extension", "refresh-cw": "refresh", server: "dns", "shield-check": "verified_user",
  sparkles: "star_shine", "square-terminal": "terminal", sun: "light_mode", sunrise: "wb_twilight",
  "trending-down": "trending_down", "trending-up": "trending_up", close: "close", menu: "menu",
  unknown: "question_mark", warning: "warning",
}

// brand / language logos (filled, currentColor): key -> [source, file]
const BRANDS = {
  // agents
  "claude-code": ["lobe", "claudecode"], codex: ["lobe", "codex"], cursor: ["lobe", "cursor"],
  "gemini-cli": ["lobe", "geminicli"], antigravity: ["lobe", "antigravity"], copilot: ["lobe", "githubcopilot"], "copilot-jetbrains": ["lobe", "githubcopilot"], "copilot-xcode": ["lobe", "githubcopilot"], "command-code": ["lobe", "commandcode"], "deepseek-harness": ["lobe", "deepseek"], reasonix: ["lobe", "deepseek"], codewhale: ["lobe", "deepseek"], openclaw: ["lobe", "openclaw"], "qoder-cn": ["lobe", "qoder"], "mimo-code": ["lobe", "xiaomimimo"], "claude-chat": ["lobe", "claude"], chatgpt: ["lobe", "openai"], "android-studio": ["si", "androidstudio"], perplexity: ["lobe", "perplexity"], "le-chat": ["lobe", "mistral"],
  vscode: ["lobe", "githubcopilot"], windsurf: ["lobe", "windsurf"], "qwen-code": ["lobe", "qwen"], qoder: ["lobe", "qoder"],
  codebuddy: ["lobe", "codebuddy"], "grok-cli": ["lobe", "grok"], "mistral-vibe": ["lobe", "mistral"], kiro: ["lobe", "kiro"],
  "kiro-cli": ["lobe", "kiro"], opencode: ["lobe", "opencode"], kilo: ["lobe", "kilocode"], amp: ["lobe", "amp"], pi: ["lobe", "pi"],
  cline: ["lobe", "cline"], "cline-cli": ["lobe", "cline"], "roo-code": ["lobe", "roocode"], trae: ["lobe", "trae"],
  goose: ["lobe", "goose"], junie: ["lobe", "junie"], "kimi-cli": ["lobe", "kimi"], custom: ["lobe", "mcp"],
  "gitlab-duo": ["si", "gitlab"], zed: ["si", "zedindustries"],
  devin: ["lobe", "devin"], zcode: ["lobe", "zai"], "cortex-code": ["lobe", "snowflake"], "mastra-code": ["lobe", "mastra"],
  "amazon-q": ["lobe", "aws"], hermes: ["lobe", "hermesagent"], "claude-desktop": ["lobe", "claude"],
  "trae-cn": ["lobe", "trae"], "grok-build": ["lobe", "grok"],
  deepagents: ["lobe", "langchain"], openhands: ["lobe", "openhands"], neovate: ["lobe", "antgroup"], rovodev: ["si", "atlassian"], bob: ["lobe", "ibm"], "jetbrains-ai": ["si", "jetbrains"],
  // model vendors
  "m:claude": ["lobe", "claude"], "m:openai": ["lobe", "openai"], "m:gemini": ["lobe", "gemini"], "m:deepseek": ["lobe", "deepseek"],
  "m:qwen": ["lobe", "qwen"], "m:kimi": ["lobe", "kimi"], "m:glm": ["lobe", "zhipu"], "m:grok": ["lobe", "xai"],
  "m:mistral": ["lobe", "mistral"], "m:meta": ["lobe", "meta"], "m:minimax": ["lobe", "minimax"], "m:gitlab": ["si", "gitlab"],
  // languages
  "l:Python": ["si", "python"], "l:TypeScript": ["si", "typescript"], "l:JavaScript": ["si", "javascript"], "l:Go": ["si", "go"],
  "l:Rust": ["si", "rust"], "l:C++": ["si", "cplusplus"], "l:C": ["si", "c"], "l:Bash": ["si", "gnubash"], "l:Shell": ["si", "gnubash"],
  "l:HTML": ["si", "html5"], "l:CSS": ["si", "css"], "l:JSON": ["si", "json"], "l:Markdown": ["si", "markdown"], "l:PHP": ["si", "php"],
  "l:Ruby": ["si", "ruby"], "l:Kotlin": ["si", "kotlin"], "l:Swift": ["si", "swift"], "l:Dart": ["si", "dart"], "l:Lua": ["si", "lua"],
  "l:TOML": ["si", "toml"], "l:YAML": ["si", "yaml"], "l:Dockerfile": ["si", "docker"], "l:TSX": ["si", "react"], "l:JSX": ["si", "react"],
  "l:Vue": ["si", "vuedotjs"], "l:Svelte": ["si", "svelte"],
}

const body = (svg) => svg.replace(/<!--[\s\S]*?-->/g, "").replace(/<title>[\s\S]*?<\/title>/g, "")
  .replace(/^[\s\S]*?<svg[^>]*>/, "").replace(/<\/svg>\s*$/, "").replace(/\s*\n\s*/g, "").replace(/ \/>/g, "/>").trim()
const attr = (svg, a) => (svg.match(new RegExp(`<svg[^>]*\\s${a}="([^"]+)"`)) || [])[1]

const ui = {}
for (const [key, name] of Object.entries(UI)) {
  const file = nm("@material-symbols", "svg-400", "rounded", name + ".svg")
  ui[key] = body(fs.readFileSync(file, "utf8"))
}

const brands = {}
const cache = {}
for (const [k, [src, file]] of Object.entries(BRANDS)) {
  const p = src === "lobe" ? nm("@lobehub", "icons-static-svg", "icons", file + ".svg") : nm("simple-icons", "icons", file + ".svg")
  if (!cache[p]) {
    const svg = fs.readFileSync(p, "utf8")
    const vb = attr(svg, "viewBox") || "0 0 24 24"
    const rule = attr(svg, "fill-rule")
    cache[p] = [vb, body(svg).replace(/ fill="currentColor"/g, ""), rule === "evenodd" ? 1 : 0]
  }
  brands[k] = cache[p]
}

// dedupe identical brand bodies through an index table
const table = [], idx = new Map()
const refs = {}
for (const [k, v] of Object.entries(brands)) {
  const key = JSON.stringify(v)
  if (!idx.has(key)) { idx.set(key, table.length); table.push(v) }
  refs[k] = idx.get(key)
}

const js = `// Generated by web/build.mjs — do not edit. Icons: Material Symbols (Apache-2.0), Simple Icons (CC0), Lobe Icons (MIT).
/** Material Symbols Rounded bodies (viewBox 0 -960 960 960) */
export const UI = ${JSON.stringify(ui)}
const T = ${JSON.stringify(table)}
const R = ${JSON.stringify(refs)}
/** [viewBox, svg body, evenodd] for a brand key, or null */
export const brandData = (k) => (k in R ? T[R[k]] : null)
`
fs.writeFileSync(path.join(OUT, "icons.js"), js)

fs.mkdirSync(path.join(OUT, "fonts"), { recursive: true })
fs.copyFileSync(nm("geist", "dist", "fonts", "geist-mono/GeistMono-Variable.woff2"), path.join(OUT, "fonts", "GeistMono.woff2"))
for (const f of fs.readdirSync(path.join(OUT, "fonts"))) if (/^(Geist|RobotoFlex)[^M]*\.woff2$/.test(f) && f !== "GeistMono.woff2") fs.rmSync(path.join(OUT, "fonts", f))

// Roboto Flex (variable: wght 100-1000, wdth 25-151) — latin + cyrillic subsets
const rfCss = fs.readFileSync(nm("@fontsource-variable", "roboto-flex", "standard.css"), "utf8")
let faces = ""
for (const sub of ["cyrillic", "latin"]) {
  const block = rfCss.split("/* roboto-flex-" + sub + "-standard-normal */")[1].split("}")[0]
  const range = block.match(/unicode-range:\s*([^;]+);/)[1]
  const file = `RobotoFlex-${sub}.woff2`
  fs.copyFileSync(nm("@fontsource-variable", "roboto-flex", "files", `roboto-flex-${sub}-standard-normal.woff2`), path.join(OUT, "fonts", file))
  faces += `@font-face { font-family: "Roboto Flex"; src: url("fonts/${file}") format("woff2"); font-weight: 100 1000; font-stretch: 25% 151%; font-display: swap; unicode-range: ${range}; }\n`
}
faces += `@font-face { font-family: "Geist Mono"; src: url("fonts/GeistMono.woff2") format("woff2"); font-weight: 100 900; font-display: swap; }\n`

// One source of colour for pages, charts and controls. Each pair is [dark, light].
// The same iris marks a primary action, selected data and a shared time interval.
const IRIS = ["#abadff", "#4846bc"]
const SKY = ["#79baf3", "#2861ab"]
const SEED = IRIS[1]
const BRAND = {
  primary: IRIS, onPrimary: ["#121336", "#ffffff"],
  primaryContainer: ["#34346c", "#e3e3ff"], onPrimaryContainer: ["#ededff", "#262659"],
  inversePrimary: [IRIS[1], IRIS[0]],
  secondary: ["#c6c7e2", "#4c506c"], onSecondary: ["#1e2239", "#ffffff"],
  secondaryContainer: ["#2c2e42", "#e7e9fa"], onSecondaryContainer: ["#dddffb", "#292d52"],
  tertiary: SKY, onTertiary: ["#10263a", "#ffffff"],
  tertiaryContainer: ["#213a53", "#dcecff"], onTertiaryContainer: ["#cee7ff", "#143553"],
  surface: ["#101113", "#f8f9fc"], onSurface: ["#f4f5f9", "#171821"],
  onSurfaceVariant: ["#b7bac6", "#505466"],
  surfaceContainerLowest: ["#0c0d10", "#ffffff"], surfaceContainerLow: ["#17181d", "#f0f2f8"],
  surfaceContainer: ["#1e1f26", "#ebedf4"], surfaceContainerHigh: ["#262831", "#e5e8f1"],
  surfaceContainerHighest: ["#31333f", "#dee1ed"],
  outline: ["#9094a9", "#686f83"], outlineVariant: ["#383a47", "#cdd1df"],
  inverseSurface: ["#f4f5f9", "#181a23"], inverseOnSurface: ["#101113", "#f4f5f9"],
}
const SERIES = {
  claude: ["#eeac89", "#a74523"], codex: SKY, storage: ["#93a4be", "#52607a"],
}
const ROLES = [
  "primary", "onPrimary", "primaryContainer", "onPrimaryContainer", "primaryFixed", "primaryFixedDim", "onPrimaryFixed",
  "secondary", "onSecondary", "secondaryContainer", "onSecondaryContainer", "tertiary", "onTertiary", "tertiaryContainer",
  "onTertiaryContainer", "tertiaryFixed", "tertiaryFixedDim", "error", "onError", "errorContainer", "onErrorContainer",
  "surface", "onSurface", "onSurfaceVariant", "surfaceDim", "surfaceBright", "surfaceContainerLowest", "surfaceContainerLow",
  "surfaceContainer", "surfaceContainerHigh", "surfaceContainerHighest", "outline", "outlineVariant", "inverseSurface",
  "inverseOnSurface", "inversePrimary", "scrim", "shadow",
]
const kebab = (k) => k.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase())
const seed = mcu.argbFromHex(SEED)
const EXTRA = { amber: "#f59e0b", coral: "#fb7185", sky: "#38bdf8", violet: "#a78bfa" }
function schemeCss(dark) {
  // Keep Material's remaining roles, including the separate error palette.
  const base = new mcu.SchemeContent(mcu.Hct.fromInt(seed), dark, 0)
  const hue = mcu.Hct.fromInt(seed).hue
  const s = new mcu.DynamicScheme({
    sourceColorArgb: seed, variant: base.variant, contrastLevel: 0, isDark: dark,
    primaryPalette: base.primaryPalette, secondaryPalette: base.secondaryPalette, tertiaryPalette: base.tertiaryPalette,
    neutralPalette: mcu.TonalPalette.fromHueAndChroma(hue, 2.5), neutralVariantPalette: mcu.TonalPalette.fromHueAndChroma(hue, 5),
  })
  let css = ""
  const index = dark ? 0 : 1
  for (const r of ROLES) {
    const value = BRAND[r]?.[index] ?? mcu.hexFromArgb(mcu.MaterialDynamicColors[r].getArgb(s))
    css += `  --md-${kebab(r)}: ${value};\n`
  }
  for (const [name, pair] of Object.entries(SERIES)) css += `  --vt-${name}: ${pair[index]};\n`
  for (const [name, hex] of Object.entries(EXTRA)) {
    const pal = mcu.TonalPalette.fromInt(mcu.Blend.harmonize(mcu.argbFromHex(hex), seed))
    const t = dark ? [80, 20, 30, 90, 82, 20] : [45, 100, 90, 10, 88, 10]
    ;["", "-on", "-container", "-on-container", "-tile", "-on-tile"].forEach((suf, i) => (css += `  --md-${name}${suf}: ${mcu.hexFromArgb(pal.tone(t[i]))};\n`))
  }
  return css
}
const tokens = `/* Generated by web/build.mjs — do not edit. Material 3 colour roles from seed ${SEED}. */\n${faces}
:root, :root[data-theme="dark"] {\n  color-scheme: dark;\n${schemeCss(true)}}
:root[data-theme="light"] {\n  color-scheme: light;\n${schemeCss(false)}}
`
fs.writeFileSync(path.join(OUT, "tokens.css"), tokens)
console.log(`icons.js ${(js.length / 1024).toFixed(1)} KB · ${Object.keys(UI).length} ui · ${Object.keys(BRANDS).length} brands`)
