package main

import (
	"bufio"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func mustUninstall(t *testing.T, id string) {
	t.Helper()
	it := findIntegration(id)
	if _, err := it.uninstall(); err != nil {
		t.Fatalf("%s uninstall: %v", id, err)
	}
	if it.installed() {
		t.Fatalf("%s: still installed", id)
	}
}

func write(t *testing.T, p, s string) {
	t.Helper()
	_ = os.MkdirAll(filepath.Dir(p), 0o755)
	if err := os.WriteFile(p, []byte(s), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestExtraHookIntegrations(t *testing.T) {
	home := testHome(t)
	t.Setenv("APPDATA", "")
	t.Setenv("KIMI_CODE_HOME", "")

	// Devin: Claude-format hooks under "hooks" in the user config, no matcher (regex)
	devin := filepath.Join(home, ".config", "devin", "config.json")
	write(t, devin, `{"version": 1}`)
	mustInstall(t, "devin")
	s := read(t, devin)
	if !strings.Contains(s, `"version": 1`) || strings.Count(s, "vibetime hook devin") != 5 || strings.Contains(s, "matcher") {
		t.Fatalf("devin: %s", s)
	}
	mustUninstall(t, "devin")

	for id, p := range map[string]string{
		"iflow":       filepath.Join(home, ".iflow", "settings.json"),
		"cortex-code": filepath.Join(home, ".snowflake", "cortex", "hooks.json"),
		"tabnine":     filepath.Join(home, ".tabnine", "agent", "settings.json"),
		"firebender":  filepath.Join(home, ".firebender", "hooks.json"),
	} {
		mustInstall(t, id)
		if s := read(t, p); strings.Count(s, "vibetime hook "+id) != 5 {
			t.Fatalf("%s: %s", id, s)
		}
		mustUninstall(t, id)
	}

	// Kimi: [[hooks]] appended to config.toml, user tables kept
	kimi := filepath.Join(home, ".kimi-code", "config.toml")
	write(t, kimi, "default_model = \"k2\"\n\n[[hooks]]\nevent = \"Stop\"\ncommand = \"notify-send done\"\n")
	mustInstall(t, "kimi-cli")
	s = read(t, kimi)
	if strings.Count(s, "vibetime hook kimi-cli") != 7 || !strings.Contains(s, "notify-send done") || !strings.HasPrefix(s, "default_model") {
		t.Fatalf("kimi: %s", s)
	}
	mustUninstall(t, "kimi-cli")
	if s = read(t, kimi); s != "default_model = \"k2\"\n\n[[hooks]]\nevent = \"Stop\"\ncommand = \"notify-send done\"\n" {
		t.Fatalf("kimi after uninstall: %q", s)
	}

	t.Setenv("OPENHANDS_PERSISTENCE_DIR", "")
	for id, c := range map[string]struct {
		path string
		n    int
	}{
		"command-code": {filepath.Join(home, ".commandcode", "settings.json"), 3},
		"deepagents":   {filepath.Join(home, ".deepagents", "hooks.json"), 6},
		"openhands":    {filepath.Join(home, ".openhands", "hooks.json"), 5},
		"bob":          {filepath.Join(home, ".bob", "settings", "settings.json"), 4},
	} {
		mustInstall(t, id)
		if s := read(t, c.path); strings.Count(s, "vibetime hook "+id) != c.n || !strings.Contains(s, `"matcher": "*"`) {
			t.Fatalf("%s: %s", id, s)
		}
		mustUninstall(t, id)
	}

	// Autohand: flat list under hooks.hooks, user hooks kept
	ah := filepath.Join(home, ".autohand", "config.json")
	write(t, ah, `{"hooks": {"enabled": false, "hooks": [{"event": "stop", "command": "say done", "enabled": true}]}}`)
	mustInstall(t, "autohand")
	s = read(t, ah)
	if strings.Count(s, "vibetime hook autohand") != 5 || !strings.Contains(s, "say done") || !strings.Contains(s, `"event": "pre-prompt"`) || !strings.Contains(s, "--event UserPromptSubmit") {
		t.Fatalf("autohand: %s", s)
	}
	mustUninstall(t, "autohand")
	if s = read(t, ah); !strings.Contains(s, "say done") || strings.Contains(s, "vibetime") {
		t.Fatalf("autohand after uninstall: %s", s)
	}

	// Neovate: plugin file in ~/.neovate/plugins
	mustInstall(t, "neovate")
	if s := read(t, filepath.Join(home, ".neovate", "plugins", "vibetime.js")); !strings.Contains(s, `const AGENT = "neovate"`) || !strings.Contains(s, "toolResult(") {
		t.Fatalf("neovate: %s", s)
	}
	mustUninstall(t, "neovate")
	// DeepSeek Harness: hooks.json + managed row in an existing cordis.patch.yml
	dp := filepath.Join(home, ".dsh", "cordis.patch.yml")
	_ = os.MkdirAll(filepath.Dir(dp), 0o755)
	_ = os.WriteFile(dp, []byte("- insert:\n    - id: mine\n      name: x\n"), 0o644)
	mustInstall(t, "deepseek-harness")
	mustInstall(t, "deepseek-harness")
	if s := read(t, dp); strings.Count(s, "id: vibetime\n") != 1 || !strings.Contains(s, "id: mine") || !strings.Contains(s, "./vibetime-dsh.mjs") {
		t.Fatalf("dsh patch: %s", s)
	}
	if s := read(t, filepath.Join(home, ".dsh", "vibetime-dsh.mjs")); !strings.Contains(s, `const AGENT = "deepseek-harness"`) || !strings.Contains(s, "tools/post-execute") {
		t.Fatalf("dsh hooks: %s", s)
	}
	mustUninstall(t, "deepseek-harness")
	if s := read(t, dp); strings.Contains(s, "vibetime") || !strings.Contains(s, "id: mine") {
		t.Fatalf("dsh after uninstall: %s", s)
	}
	mustInstall(t, "refact")
	if s := read(t, filepath.Join(home, ".config", "refact", "integrations.d", "mcp_stdio_vibetime.yaml")); !strings.Contains(s, "mcp --agent refact") || !strings.Contains(s, "on_your_laptop: true") {
		t.Fatalf("refact: %s", s)
	}
	mustInstall(t, "aiderdesk")
	if s := read(t, filepath.Join(home, ".aider-desk", "extensions", "vibetime.js")); !strings.Contains(s, `const AGENT = "aiderdesk"`) || !strings.Contains(s, "onToolFinished") {
		t.Fatalf("aiderdesk: %s", s)
	}
	mustUninstall(t, "aiderdesk")

	// ZCode: {"hooks":{"enabled":true,"events":{...}}}, other settings kept
	zc := filepath.Join(home, ".zcode", "cli", "config.json")
	write(t, zc, `{"model": "glm-5"}`)
	mustInstall(t, "zcode")
	s = read(t, zc)
	if strings.Count(s, "vibetime hook zcode") != 5 || !strings.Contains(s, `"enabled": true`) || !strings.Contains(s, `"timeoutMs": 15000`) || !strings.Contains(s, "glm-5") {
		t.Fatalf("zcode: %s", s)
	}
	mustUninstall(t, "zcode")
	if s = read(t, zc); strings.Contains(s, "hooks") || !strings.Contains(s, "glm-5") {
		t.Fatalf("zcode after uninstall: %s", s)
	}

	// Aider: notifications-command in ~/.aider.conf.yml
	aider := filepath.Join(home, ".aider.conf.yml")
	write(t, aider, "model: sonnet\nnotifications: false\n")
	mustInstall(t, "aider")
	s = read(t, aider)
	if !strings.Contains(s, "model: sonnet\n") || strings.Contains(s, "notifications: false") ||
		!strings.Contains(s, "notifications-command: '/x/vibetime hook aider --event Stop'  # vibetime") {
		t.Fatalf("aider: %s", s)
	}
	mustUninstall(t, "aider")
	if s = read(t, aider); s != "model: sonnet\n" {
		t.Fatalf("aider after uninstall: %q", s)
	}
	write(t, aider, "notifications-command: say done\n")
	if _, err := findIntegration("aider").install("/x/vibetime"); err == nil {
		t.Fatal("aider: user notifications-command must not be replaced")
	}
}

func TestExtraMCPIntegrations(t *testing.T) {
	home := testHome(t)
	t.Setenv("APPDATA", "")
	t.Setenv("HERMES_HOME", "")

	zed := filepath.Join(home, ".config", "zed", "settings.json")
	write(t, zed, "// Zed settings\n{\n  \"theme\": \"One Dark\",\n}\n")
	mustInstall(t, "zed")
	s := read(t, zed)
	if !strings.Contains(s, `"context_servers"`) || !strings.Contains(s, `"source": "custom"`) || !strings.Contains(s, `"theme": "One Dark"`) {
		t.Fatalf("zed: %s", s)
	}
	mustUninstall(t, "zed")

	t.Setenv("KODE_CONFIG_DIR", "")
	t.Setenv("FORGE_CONFIG", "")
	for id, c := range map[string]struct{ path, key string }{
		"blackbox": {filepath.Join(home, ".blackboxcli", "settings.json"), `"mcpServers"`},
		"pochi":    {filepath.Join(home, ".pochi", "config.jsonc"), `"mcp"`},
		"forge":    {filepath.Join(home, ".forge", ".mcp.json"), `"mcpServers"`},
	} {
		mustInstall(t, id)
		if s := read(t, c.path); !strings.Contains(s, c.key) || !strings.Contains(s, `"`+id+`"`) {
			t.Fatalf("%s: %s", id, s)
		}
		mustUninstall(t, id)
	}

	mustInstall(t, "continue")
	if s := read(t, filepath.Join(home, ".continue", "settings.json")); !strings.Contains(s, "hook continue --event PostToolUse") {
		t.Fatalf("continue hooks: %s", s)
	}
	if s := read(t, filepath.Join(home, ".continue", "mcpServers", "vibetime.json")); !strings.Contains(s, `"--agent",`) {
		t.Fatalf("continue: %s", s)
	}

	// Goose: entry added under the existing extensions map with its indentation
	goose := filepath.Join(home, ".config", "goose", "config.yaml")
	orig := "GOOSE_PROVIDER: openai\nextensions:\n    developer:\n        enabled: true\n        name: developer\n        type: builtin\nGOOSE_MODEL: gpt-5\n"
	write(t, goose, orig)
	mustInstall(t, "goose")
	s = read(t, goose)
	want := "extensions:\n    vibetime:\n        name: vibetime\n        type: stdio\n        cmd: '/x/vibetime'\n        args: [mcp, --agent, goose]\n        enabled: true\n        timeout: 300\n    developer:"
	if !strings.Contains(s, want) || !strings.HasSuffix(s, "GOOSE_MODEL: gpt-5\n") {
		t.Fatalf("goose: %s", s)
	}
	if s := read(t, filepath.Join(home, ".agents", "plugins", "vibetime", "hooks", "hooks.json")); !strings.Contains(s, "hook goose --event Stop") {
		t.Fatalf("goose hooks: %s", s)
	}
	mustUninstall(t, "goose")
	if exists(filepath.Join(home, ".agents", "plugins", "vibetime")) {
		t.Fatal("goose plugin dir left")
	}
	if s = read(t, goose); s != orig {
		t.Fatalf("goose after uninstall: %q", s)
	}

	// Hermes: plugin dir + plugins.enabled; an old MCP entry is migrated away
	hermes := filepath.Join(home, ".hermes", "config.yaml")
	write(t, hermes, "model:\n  default: hermes-4\nmcp_servers:\n  vibetime:\n    command: '/x/vibetime'\n    args: [mcp, --agent, hermes]\n")
	mustInstall(t, "hermes")
	s = read(t, hermes)
	if s != "model:\n  default: hermes-4\nmcp_servers: {}\nplugins:\n  enabled:\n    - vibetime\n" {
		t.Fatalf("hermes: %q", s)
	}
	if s := read(t, filepath.Join(home, ".hermes", "plugins", "vibetime", "__init__.py")); !strings.Contains(s, `BIN = "/x/vibetime"`) {
		t.Fatalf("hermes plugin: %s", s)
	}
	read(t, filepath.Join(home, ".hermes", "plugins", "vibetime", "plugin.yaml"))
	mustInstall(t, "hermes")
	if s2 := read(t, hermes); s2 != s {
		t.Fatalf("hermes reinstall changed config: %q", s2)
	}
	mustUninstall(t, "hermes")
}

func TestYAMLEnableListItem(t *testing.T) {
	for in, want := range map[string]string{
		"plugins:\n  enabled:\n    - a\n  x: 1\n":     "plugins:\n  enabled:\n    - vibetime\n    - a\n  x: 1\n",
		"plugins:\n  enabled:\n  - a\n  - vibetime\n": "plugins:\n  enabled:\n  - a\n  - vibetime\n",
		"plugins:\n  enabled: [a, b]\n":               "plugins:\n  enabled: [vibetime, a, b]\n",
		"plugins:\n  enabled: []\n":                   "plugins:\n  enabled: [vibetime]\n",
		"plugins:\n    disabled:\n      - x\n":        "plugins:\n    enabled:\n        - vibetime\n    disabled:\n      - x\n",
		"plugins: {}\n":                               "plugins:\n  enabled:\n    - vibetime\n",
	} {
		if got := yamlEnableListItem(in, "plugins", "enabled", "vibetime"); got != want {
			t.Errorf("%q -> %q, want %q", in, got, want)
		}
	}
}

func TestDevinRunsClaudeHooks(t *testing.T) {
	testHome(t)
	t.Setenv("DEVIN_PROJECT_DIR", "/work/app")
	cfg := loadConfig()
	evs := hookEvents(cfg, "devin", "UserPromptSubmit", map[string]any{"session_id": "s1", "prompt": "fix it"})
	if len(evs) != 1 || evs[0].Cwd != "/work/app" || evs[0].Type != "prompt" {
		t.Fatalf("devin: %+v", evs)
	}
}

func TestGptmePlugins(t *testing.T) {
	dir := `/h/.vibetime/gptme`
	cases := []struct{ in, want string }{
		{"", "[plugins]\npaths = [\"/h/.vibetime/gptme\"]\n"},
		{"[env]\nX = \"1\"\n", "[env]\nX = \"1\"\n\n[plugins]\npaths = [\"/h/.vibetime/gptme\"]\n"},
		{"[plugins]\npaths = [\"~/p\"]\nenabled = [\"tts\"]\n[mcp]\nenabled = true\n",
			"[plugins]\npaths = [\"~/p\", \"/h/.vibetime/gptme\"]\nenabled = [\"tts\", \"vibetime\"]\n[mcp]\nenabled = true\n"},
		{"[plugins]\nenabled = []\n", "[plugins]\npaths = [\"/h/.vibetime/gptme\"]\nenabled = []\n"},
	}
	for _, c := range cases {
		got, err := gptmeEditPlugins(c.in, dir, true)
		if err != nil || got != c.want {
			t.Fatalf("add %q:\n got %q\nwant %q (%v)", c.in, got, c.want, err)
		}
		again, _ := gptmeEditPlugins(got, dir, true)
		if again != got {
			t.Fatalf("not idempotent: %q", again)
		}
		back, _ := gptmeEditPlugins(got, dir, false)
		if strings.Contains(back, "vibetime") {
			t.Fatalf("remove: %q", back)
		}
	}
	if _, err := gptmeEditPlugins("[plugins]\npaths = [\n  \"a\",\n]\n", dir, true); err == nil {
		t.Fatal("multi-line paths must be refused")
	}

	home := testHome(t)
	mustInstall(t, "gptme")
	if s := read(t, filepath.Join(home, ".vibetime", "gptme", "vibetime", "hooks", "vibetime_hooks.py")); !strings.Contains(s, `AGENT = "gptme"`) {
		t.Fatalf("gptme plugin: %s", s)
	}
	mustUninstall(t, "gptme")
}

func TestSweepIntegrations(t *testing.T) {
	home := testHome(t)
	files := map[string][2]string{
		"oh-my-pi":         {filepath.Join(home, ".omp", "agent", "extensions", "vibetime.js"), `"oh-my-pi"`},
		"open-interpreter": {filepath.Join(home, ".openinterpreter", "hooks.json"), "hook open-interpreter --event UserPromptSubmit"},
		"reasonix":         {filepath.Join(home, ".reasonix", "settings.json"), "hook reasonix --event SessionStart"},
		"deepcode":         {filepath.Join(home, ".deepcode", "hooks.json"), "hook deepcode --event PostToolUse"},
		"openharness":      {filepath.Join(home, ".openharness", "settings.json"), `"user_prompt_submit"`},
		"claw-code":        {filepath.Join(home, ".claw", "settings.json"), `"mcpServers"`},
	}
	if runtime.GOOS == "windows" {
		delete(files, "reasonix")
	}
	for id, f := range files {
		mustInstall(t, id)
		if s := read(t, f[0]); !strings.Contains(s, f[1]) {
			t.Fatalf("%s: %s", id, s)
		}
		mustUninstall(t, id)
	}

	cfg := filepath.Join(home, ".jcode", "config.toml")
	os.MkdirAll(filepath.Dir(cfg), 0o755)
	orig := "[ui]\nx = 1\n\n[hooks]\n# comment\nturn_end = \"notify\"\n\n[mcp]\ny = 2\n"
	os.WriteFile(cfg, []byte(orig), 0o644)
	mustInstall(t, "jcode")
	mustInstall(t, "jcode")
	s := read(t, cfg)
	if strings.Count(s, "[hooks]") != 1 || strings.Count(s, "turn_end") != 1 || strings.Count(s, "session_start = ") != 1 ||
		!strings.Contains(s, "hook jcode --event PostToolUse") || strings.Index(s, "post_tool") > strings.Index(s, "[mcp]") {
		t.Fatalf("jcode: %s", s)
	}
	mustUninstall(t, "jcode")
	if s := read(t, cfg); s != orig {
		t.Fatalf("jcode uninstall: %q", s)
	}
	os.WriteFile(cfg, []byte("[ui]\nx = 1"), 0o644)
	mustInstall(t, "jcode")
	if s := read(t, cfg); !strings.Contains(s, "x = 1\n\n"+dshBegin+"\n[hooks]\nsession_start") {
		t.Fatalf("jcode new table: %q", s)
	}
	mustUninstall(t, "jcode")
}

func TestSweep2Integrations(t *testing.T) {
	home := testHome(t)
	files := map[string][2]string{
		"codewhale":  {filepath.Join(home, ".codewhale", "config.toml"), "event = \"tool_call_after\""},
		"claurst":    {filepath.Join(xdgConfig("claurst"), "settings.json"), "hook claurst --event Stop"},
		"qoder-cn":   {filepath.Join(home, ".qoder-cn", "settings.json"), "hook qoder-cn --event SessionStart"},
		"mimo-code":  {filepath.Join(xdgConfig("mimocode"), "plugins", "vibetime.js"), `"mimo-code"`},
		"every-code": {filepath.Join(home, ".code", "config.toml"), "[mcp_servers.vibetime]"},
		"xum":        {filepath.Join(home, ".xum", "mcp.jsonc"), `"vibetime": "`},
	}
	for id, f := range files {
		mustInstall(t, id)
		if s := read(t, f[0]); !strings.Contains(s, f[1]) {
			t.Fatalf("%s: %s", id, s)
		}
		mustUninstall(t, id)
	}
	cfg := filepath.Join(home, ".codewhale", "config.toml")
	os.WriteFile(cfg, []byte("[hooks]\nenabled = true\n"), 0o644)
	mustInstall(t, "codewhale")
	if s := read(t, cfg); strings.Count(s, "[[hooks.hooks]]") != 5 || !strings.HasPrefix(s, "[hooks]\nenabled = true\n\n") {
		t.Fatalf("codewhale: %s", s)
	}
	mustUninstall(t, "codewhale")
}

func TestOpenClaw(t *testing.T) {
	home := testHome(t)
	cfg := filepath.Join(home, ".openclaw", "openclaw.json")
	os.MkdirAll(filepath.Dir(cfg), 0o755)
	os.WriteFile(cfg, []byte(`{"plugins": {"allow": ["x"], "entries": {"x": {"enabled": true}}}, "agents": {}}`), 0o644)
	mustInstall(t, "openclaw")
	mustInstall(t, "openclaw")
	s := read(t, cfg)
	if strings.Count(s, "vibetime-plugin") != 1 || !strings.Contains(s, `"allowConversationAccess": true`) || strings.Count(s, `"vibetime"`) != 2 {
		t.Fatalf("openclaw config: %s", s)
	}
	for _, f := range []string{"index.js", "package.json", "openclaw.plugin.json"} {
		read(t, filepath.Join(home, ".openclaw", "vibetime-plugin", f))
	}
	mustUninstall(t, "openclaw")
	if s := read(t, cfg); strings.Contains(s, "vibetime") || !strings.Contains(s, `"x"`) {
		t.Fatalf("openclaw uninstall: %s", s)
	}
}

func TestClineHooks(t *testing.T) {
	home := testHome(t)
	dir := filepath.Join(home, "Documents", "Cline", "Hooks")
	os.MkdirAll(dir, 0o755)
	os.WriteFile(filepath.Join(dir, "PreToolUse"), []byte("#!/bin/sh\necho mine\n"), 0o755)
	os.WriteFile(filepath.Join(dir, "TaskStart"), []byte("#!/bin/sh\necho mine\n"), 0o755)
	mustInstall(t, "cline")
	if s := read(t, filepath.Join(dir, "PostToolUse")); !strings.Contains(s, "hook cline --event PostToolUse") {
		t.Fatalf("cline: %s", s)
	}
	if s := read(t, filepath.Join(dir, "TaskStart")); strings.Contains(s, "vibetime") {
		t.Fatalf("cline overwrote user hook: %s", s)
	}
	mustUninstall(t, "cline")
	read(t, filepath.Join(dir, "TaskStart"))
	read(t, filepath.Join(dir, "PreToolUse"))
}

func TestKodeSeedsFromClaude(t *testing.T) {
	home := testHome(t)
	write(t, filepath.Join(home, ".claude", "settings.json"), `{"permissions": {"allow": ["Bash"]}}`)
	mustInstall(t, "kode")
	s := read(t, filepath.Join(home, ".kode", "settings.json"))
	if !strings.Contains(s, `"Bash"`) || !strings.Contains(s, "hook kode --event Stop") {
		t.Fatalf("kode: %s", s)
	}
	mustUninstall(t, "kode")
}

func TestMastraCodeHooks(t *testing.T) {
	home := testHome(t)
	f := filepath.Join(home, ".mastracode", "hooks.json")
	write(t, f, `{"Stop": [{"type": "command", "command": "say done"}]}`)
	mustInstall(t, "mastra-code")
	mustInstall(t, "mastra-code")
	s := read(t, f)
	if strings.Count(s, "hook mastra-code --event Stop") != 1 || !strings.Contains(s, "say done") {
		t.Fatalf("mastra: %s", s)
	}
	mustUninstall(t, "mastra-code")
	if s := read(t, f); !strings.Contains(s, "say done") || strings.Contains(s, "vibetime") {
		t.Fatalf("mastra uninstall: %s", s)
	}
}

func TestRovoDevHooks(t *testing.T) {
	home := testHome(t)
	cfg := filepath.Join(home, ".rovodev", "config.yml")
	orig := "agent:\n  model: x\neventHooks:\n  logFile: /tmp/h.log\n  events:\n  - name: on_complete\n    commands:\n    - command: say done\nsessions:\n  persistenceDir: /tmp/s\n"
	write(t, cfg, orig)
	mustInstall(t, "rovodev")
	mustInstall(t, "rovodev")
	s := read(t, cfg)
	if strings.Count(s, "hook rovodev --event on_tool_end") != 1 || strings.Contains(s, "--event on_complete") ||
		!strings.Contains(s, "  events:\n  - name: on_session_start\n    commands:\n      - command: '/x/vibetime hook rovodev --event on_session_start'\n") ||
		!strings.HasSuffix(s, "say done\nsessions:\n  persistenceDir: /tmp/s\n") {
		t.Fatalf("rovodev: %s", s)
	}
	mustUninstall(t, "rovodev")
	if s := read(t, cfg); s != orig {
		t.Fatalf("rovodev uninstall: %q", s)
	}
	// fresh config
	write(t, cfg, "agent:\n  model: x\n")
	mustInstall(t, "rovodev")
	if s := read(t, cfg); !strings.Contains(s, "eventHooks:\n  events:\n    - name: on_session_start\n") {
		t.Fatalf("rovodev fresh: %s", s)
	}
}

func TestGrokBuildHooks(t *testing.T) {
	home := testHome(t)
	t.Setenv("GROK_HOME", "")
	mustInstall(t, "grok-build")
	if s := read(t, filepath.Join(home, ".grok", "hooks", "vibetime.json")); !strings.Contains(s, "hook grok-build --event PostToolUse") {
		t.Fatalf("grok: %s", s)
	}
	mustUninstall(t, "grok-build")
}

func TestTraeHooks(t *testing.T) {
	home := testHome(t)
	for _, c := range []struct{ id, dir string }{{"trae", ".trae"}, {"trae-cn", ".trae-cn"}} {
		p := filepath.Join(home, c.dir, "hooks.json")
		mustInstall(t, c.id)
		mustInstall(t, c.id) // idempotent
		s := read(t, p)
		if !strings.HasPrefix(s, "{\n  \"version\": 1") || !strings.Contains(s, "hook "+c.id+" --event PostToolUse") ||
			strings.Count(s, "--event Stop") != 1 || strings.Contains(s, "SessionEnd") {
			t.Fatalf("%s: %s", c.id, s)
		}
		mustUninstall(t, c.id)
		if s := read(t, p); strings.Contains(s, "vibetime") {
			t.Fatalf("%s uninstall: %s", c.id, s)
		}
	}
}

func TestClawXumKiroHooks(t *testing.T) {
	home := testHome(t)
	t.Setenv("CLAW_CONFIG_HOME", "")
	mustInstall(t, "claw-code")
	if s := read(t, filepath.Join(home, ".claw", "settings.json")); !strings.Contains(s, "hook claw-code --event PostToolUseFailure") ||
		!strings.Contains(s, "mcp") || strings.Contains(s, "--event Stop") {
		t.Fatalf("claw: %s", s)
	}
	mustUninstall(t, "claw-code")

	post := filepath.Join(home, ".xum", "tool_post")
	mustInstall(t, "xum")
	if s := read(t, post); !strings.HasPrefix(s, "#!/usr/bin/env bash") || !strings.Contains(s, " hook xum --event PostToolUse") {
		t.Fatalf("xum: %s", s)
	}
	if fi, _ := os.Stat(post); fi.Mode()&0o100 == 0 {
		t.Fatal("xum tool_post not executable")
	}
	mustUninstall(t, "xum")
	if exists(post) {
		t.Fatal("xum tool_post left behind")
	}
	write(t, post, "#!/bin/sh\nruff check .\n")
	mustInstall(t, "xum")
	mustUninstall(t, "xum")
	if s := read(t, post); s != "#!/bin/sh\nruff check .\n" {
		t.Fatalf("user tool_post changed: %s", s)
	}

	mustInstall(t, "kiro")
	mustInstall(t, "kiro-cli")
	if s := read(t, filepath.Join(home, ".kiro", "hooks", "vibetime.json")); strings.Count(s, "--event Stop") != 1 {
		t.Fatalf("kiro: %s", s)
	}
}

func TestPoolHooks(t *testing.T) {
	user := "model: x\nhooks:\n  stop_hook_max_continuations: 1\n  PreToolUse:\n  - name: block-sudo\n    matcher: shell\n    command: /x/block.sh\n  Stop: []\ntools:\n  shell: allow\n"
	out, err := poolSetHooks(user, "/bin/vibetime")
	if err != nil {
		t.Fatal(err)
	}
	for _, ev := range poolEvents {
		if !strings.Contains(out, " hook pool --event "+ev) {
			t.Fatalf("missing %s:\n%s", ev, out)
		}
	}
	if !strings.Contains(out, "  PreToolUse:\n  - name: block-sudo") || !strings.Contains(out, "tools:\n  shell: allow") {
		t.Fatalf("user config damaged:\n%s", out)
	}
	again, _ := poolSetHooks(out, "/bin/vibetime")
	if again != out {
		t.Fatalf("not idempotent:\n%s\n---\n%s", out, again)
	}
	if back := poolRemoveHooks(out); back != strings.Replace(user, "  Stop: []\n", "", 1) {
		t.Fatalf("uninstall:\n%q", back)
	}
	fresh, _ := poolSetHooks("", "/bin/vibetime")
	if poolRemoveHooks(fresh) != "\n" && poolRemoveHooks(fresh) != "" {
		t.Fatalf("fresh uninstall: %q", poolRemoveHooks(fresh))
	}
	testHome(t)
	mustInstall(t, "pool")
	mustInstall(t, "muse-code")
	if s := read(t, filepath.Join(os.Getenv("HOME"), ".config", "muse", "settings.json")); !strings.Contains(s, `"schema_version": 1`) || !strings.Contains(s, "hook muse-code --event PostLLMCall") || strings.Contains(s, "mcp_servers") {
		t.Fatalf("muse: %s", s)
	}
	mustUninstall(t, "pool")
	mustUninstall(t, "muse-code")
}

func TestPickIntegrations(t *testing.T) {
	testHome(t)
	var cands []*integration
	for _, id := range []string{"claude-code", "codex", "cursor", "gemini-cli"} {
		cands = append(cands, findIntegration(id))
	}
	chosen := map[string]bool{"claude-code": true, "codex": true, "cursor": true, "gemini-cli": true}
	pickIntegrations(bufio.NewReader(strings.NewReader("n\n1,3-4\ncursor\n\n")), &Config{Lang: "en"}, cands, chosen)
	if !chosen["claude-code"] || chosen["codex"] || chosen["cursor"] || !chosen["gemini-cli"] {
		t.Fatalf("%v", chosen)
	}
}
