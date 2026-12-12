package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func testHome(t *testing.T) string {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	t.Setenv("XDG_CONFIG_HOME", "")
	t.Setenv("VIBETIME_HOME", filepath.Join(home, ".vibetime"))
	for _, k := range []string{"COPILOT_HOME", "VIBE_HOME", "PI_CODING_AGENT_DIR"} {
		t.Setenv(k, "")
	}
	return home
}

func mustInstall(t *testing.T, id string) []string {
	t.Helper()
	it := findIntegration(id)
	if it == nil {
		t.Fatalf("no integration %s", id)
	}
	var paths []string
	for i := 0; i < 2; i++ { // idempotent
		p, err := it.install("/x/vibetime")
		if err != nil {
			t.Fatalf("%s install: %v", id, err)
		}
		paths = p
	}
	if !it.installed() {
		t.Fatalf("%s: not detected as installed", id)
	}
	return paths
}

func read(t *testing.T, p string) string {
	t.Helper()
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func TestNewHookIntegrations(t *testing.T) {
	home := testHome(t)

	// Factory: standalone hooks.json keyed by event name (no "hooks" wrapper)
	mustInstall(t, "factory-droid")
	s := read(t, filepath.Join(home, ".factory", "hooks.json"))
	if !strings.HasPrefix(strings.TrimSpace(s), `{
  "SessionStart"`) || strings.Contains(s, `"hooks": {`) || strings.Count(s, "vibetime hook factory-droid") != 5 {
		t.Fatalf("factory: %s", s)
	}
	// Factory: hooks living in settings.json are edited in place
	home = testHome(t)
	os.MkdirAll(filepath.Join(home, ".factory"), 0o755)
	os.WriteFile(filepath.Join(home, ".factory", "settings.json"), []byte(`{"model": "x", "hooks": {}}`), 0o644)
	mustInstall(t, "factory-droid")
	if exists(filepath.Join(home, ".factory", "hooks.json")) || !strings.Contains(read(t, filepath.Join(home, ".factory", "settings.json")), "vibetime hook") {
		t.Fatal("factory settings.json not used")
	}

	// Augment: ms timeouts, PromptSubmit
	mustInstall(t, "augment")
	if s := read(t, filepath.Join(home, ".augment", "settings.json")); !strings.Contains(s, "PromptSubmit") || !strings.Contains(s, "15000") {
		t.Fatalf("augment: %s", s)
	}
	// Grok: no matcher (its matchers are exact tool names)
	mustInstall(t, "grok-cli")
	if s := read(t, filepath.Join(home, ".grok", "user-settings.json")); strings.Contains(s, "matcher") || !strings.Contains(s, "StopFailure") {
		t.Fatalf("grok: %s", s)
	}
	// Letta: tool events need a matcher
	mustInstall(t, "letta")
	if s := read(t, filepath.Join(home, ".letta", "settings.json")); strings.Count(s, `"matcher": "*"`) != 2 {
		t.Fatalf("letta: %s", s)
	}

	// Crush: flat list in crush.json, user hooks kept
	crush := filepath.Join(home, ".config", "crush", "crush.json")
	os.MkdirAll(filepath.Dir(crush), 0o755)
	os.WriteFile(crush, []byte(`{"hooks": {"PreToolUse": [{"matcher": "^bash$", "command": "./guard.sh"}]}}`), 0o644)
	mustInstall(t, "crush")
	s = read(t, crush)
	if !strings.Contains(s, "guard.sh") || !strings.Contains(s, `"TurnEnd": [`) || strings.Count(s, "vibetime hook crush") != 7 {
		t.Fatalf("crush: %s", s)
	}
	if _, err := findIntegration("crush").uninstall(); err != nil {
		t.Fatal(err)
	}
	if s = read(t, crush); strings.Contains(s, "vibetime") || !strings.Contains(s, "guard.sh") {
		t.Fatalf("crush uninstall: %s", s)
	}

	// Mistral Vibe: TOML [[hooks]] tables appended next to the user's own
	vibe := filepath.Join(home, ".vibe", "hooks.toml")
	os.MkdirAll(filepath.Dir(vibe), 0o755)
	user := "[[hooks]]\nname = \"deny-rm\"\ntype = \"pre_tool\"\ncommand = \"guard\"\n"
	os.WriteFile(vibe, []byte(user), 0o644)
	mustInstall(t, "mistral-vibe")
	s = read(t, vibe)
	if strings.Count(s, "[[hooks]]") != 3 || !strings.Contains(s, `command = "/x/vibetime hook mistral-vibe --event post_agent"`) || !strings.Contains(s, `match = "main"`) {
		t.Fatalf("vibe: %s", s)
	}
	if _, err := findIntegration("mistral-vibe").uninstall(); err != nil {
		t.Fatal(err)
	}
	if s = read(t, vibe); s != user {
		t.Fatalf("vibe uninstall: %q", s)
	}

	// Kiro CLI: own file in ~/.kiro/hooks
	mustInstall(t, "kiro-cli")
	if s := read(t, filepath.Join(home, ".kiro", "hooks", "vibetime.json")); !strings.Contains(s, `"trigger": "UserPromptSubmit"`) || !strings.Contains(s, `"version": "v1"`) {
		t.Fatalf("kiro: %s", s)
	}

	// Plugins
	for id, p := range map[string]string{
		"amp":       filepath.Join(home, ".config", "amp", "plugins", "vibetime.ts"),
		"pi":        filepath.Join(home, ".pi", "agent", "extensions", "vibetime.js"),
		"cline-cli": filepath.Join(home, ".cline", "plugins", "vibetime.js"),
		"kilo":      filepath.Join(home, ".config", "kilo", "plugin", "vibetime.js"),
	} {
		mustInstall(t, id)
		if s := read(t, p); !strings.Contains(s, `const BIN = "/x/vibetime"`) || !strings.Contains(s, `const AGENT = "`+id+`"`) || strings.Contains(s, "__VIBETIME") {
			t.Fatalf("%s plugin: %.300s", id, s)
		}
	}
}

func TestCopilotVSCodeShareHooks(t *testing.T) {
	home := testHome(t)
	file := filepath.Join(home, ".copilot", "hooks", "vibetime.json")
	mustInstall(t, "copilot")
	mustInstall(t, "vscode")
	cfg := loadConfig()
	cfg.Integrations = map[string]IntegrationState{"copilot": {Method: "hooks"}, "vscode": {Method: "hooks"}}
	if err := cfg.save(); err != nil {
		t.Fatal(err)
	}
	findIntegration("vscode").uninstall()
	if !exists(file) {
		t.Fatal("vscode uninstall removed the file Copilot CLI still uses")
	}
	cfg.Integrations = map[string]IntegrationState{"copilot": {Method: "hooks"}}
	cfg.save()
	findIntegration("copilot").uninstall()
	if exists(file) {
		t.Fatal("copilot uninstall kept the file")
	}

	for _, k := range []string{"VSCODE_CRASH_REPORTER_PROCESS_TYPE", "VSCODE_ESM_ENTRYPOINT", "VSCODE_AMD_ENTRYPOINT", "ELECTRON_RUN_AS_NODE", "VSCODE_PID", "VIBETIME_AGENT_HOST"} {
		t.Setenv(k, "")
	}
	if editorHost() {
		t.Fatal("editorHost without VS Code env")
	}
	t.Setenv("VSCODE_ESM_ENTRYPOINT", "vs/workbench/api/node/extensionHostProcess")
	if !editorHost() {
		t.Fatal("extension host not detected")
	}
}

func TestNewHookPayloads(t *testing.T) {
	testHome(t)
	cfg := &Config{Machine: "m"}

	// Augment: PromptSubmit + conversation_id + workspace_roots + user_prompt
	evs := hookEvents(cfg, "augment", "PromptSubmit", map[string]any{"conversation_id": "c1", "workspace_roots": []any{"/opt/A"}, "user_prompt": "add tests"})
	if len(evs) != 1 || evs[0].Type != "prompt" || evs[0].Session != "c1" || evs[0].Cwd != "/opt/A" || evs[0].Title != "add tests" {
		t.Fatalf("augment: %+v", evs)
	}

	// Letta: no session id in Stop -> keyed by the agent process; working_directory; tool_result.status
	evs = hookEvents(cfg, "letta", "UserPromptSubmit", map[string]any{"working_directory": "/opt/L", "prompt": "hi", "conversation_id": "x", "timestamp": float64(1_700_000_000_000)})
	if len(evs) != 1 || evs[0].Cwd != "/opt/L" || evs[0].Session == "" {
		t.Fatalf("letta prompt: %+v", evs)
	}
	sess := evs[0].Session
	evs = hookEvents(cfg, "letta", "PostToolUse", map[string]any{"working_directory": "/opt/L", "tool_name": "Bash", "tool_input": map[string]any{"command": "ls"}, "tool_result": map[string]any{"status": "error"}})
	if len(evs) != 1 || !evs[0].Error || evs[0].Session != sess {
		t.Fatalf("letta tool: %+v", evs)
	}
	evs = hookEvents(cfg, "letta", "Stop", map[string]any{"working_directory": "/opt/L", "timestamp": float64(1_700_000_005_000)})
	if len(evs) != 1 || evs[0].Type != "turn_end" || evs[0].DurationMs != 5000 || evs[0].Session != sess {
		t.Fatalf("letta stop: %+v", evs)
	}

	// Crush: TurnStart / StopFailure
	evs = hookEvents(cfg, "crush", "TurnStart", map[string]any{"session_id": "k1", "cwd": "/opt/C"})
	if len(evs) != 1 || evs[0].Type != "prompt" {
		t.Fatalf("crush start: %+v", evs)
	}
	evs = hookEvents(cfg, "crush", "StopFailure", map[string]any{"session_id": "k1", "error": "rate limit"})
	if len(evs) != 1 || evs[0].Type != "turn_end" || !evs[0].Error || evs[0].Cwd != "/opt/C" {
		t.Fatalf("crush fail: %+v", evs)
	}

	// Mistral Vibe: no prompt hook, the turn clock starts at the first tool
	evs = hookEvents(cfg, "mistral-vibe", "post_tool", map[string]any{"session_id": "v1", "cwd": "/opt/V", "tool_name": "file_system.edit",
		"tool_input": map[string]any{"path": "/opt/V/a.py"}, "tool_status": "failure", "tool_error": "boom", "timestamp": float64(1_700_000_000_000)})
	if len(evs) != 1 || !evs[0].Error || len(evs[0].Files) != 1 {
		t.Fatalf("vibe tool: %+v", evs)
	}
	evs = hookEvents(cfg, "mistral-vibe", "post_agent", map[string]any{"session_id": "v1", "timestamp": float64(1_700_000_002_000)})
	if len(evs) != 1 || evs[0].Type != "turn_end" || evs[0].DurationMs != 2000 {
		t.Fatalf("vibe turn: %+v", evs)
	}
}

func TestVersionedHookBackupPreservesOriginal(t *testing.T) {
	testHome(t)
	path := h(".trae", "hooks.json")
	original := `{"custom": true}`
	write(t, path, original)
	mustInstall(t, "trae")
	backups, err := filepath.Glob(vtPath("backups", "*.bak"))
	if err != nil || len(backups) != 1 || read(t, backups[0]) != original {
		t.Fatalf("expected one backup of the unmodified config, got %v (%v)", backups, err)
	}
	write(t, path, `{"version": 3}`)
	mustInstall(t, "trae")
	if !strings.Contains(read(t, path), `"version": 3`) {
		t.Fatal("overwrote the user's schema version")
	}
}

func TestStandalonePluginQueues(t *testing.T) {
	for _, tc := range []struct{ id, src, sync string }{
		{"amp", ampPlugin, "true"}, {"pi", piPlugin, "true"},
		{"openclaw", openclawPlugin, "false"}, {"opencode", opencodePlugin, "true"},
	} {
		t.Run(tc.id, func(t *testing.T) {
			dir := t.TempDir()
			calls := 0
			f := pluginFileFns(func() string { calls++; return dir }, "plugin.js", tc.src, tc.id)
			path := filepath.Join(dir, "plugin.js")
			if _, err := f.install("/bin/vibetime"); err != nil {
				t.Fatal(err)
			}
			src := read(t, path)
			if strings.Contains(src, "__VIBETIME") || strings.Count(src, "function push(") != 1 ||
				!strings.Contains(src, "const SYNC_ON_END = "+tc.sync) {
				t.Fatal("missing or invalid inlined queue")
			}
			before, err := os.Stat(path)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := f.install("/bin/vibetime"); err != nil {
				t.Fatal(err)
			}
			if after, err := os.Stat(path); err != nil || !os.SameFile(before, after) {
				t.Fatal("replaced an unchanged plugin")
			}
			if _, err := f.uninstall(); err != nil || calls != 3 || exists(path) {
				t.Fatalf("expected one path lookup per operation, got %d (%v)", calls, err)
			}
		})
	}
}

func TestHookInputSources(t *testing.T) {
	t.Setenv("JCODE_HOOK_PAYLOAD", `{"session_id":"env"}`)
	if got := readHookPayload("jcode", nil)["session_id"]; got != "env" {
		t.Fatalf("jcode: %v", got)
	}
	t.Setenv("DEEPSEEK_SESSION_ID", "env")
	p := readHookPayload("codewhale", strings.NewReader(`{"session_id":"stdin","tool_input":{"path":"a"}}`))
	if p["session_id"] != "env" || sub(p, "tool_input")["path"] != "a" {
		t.Fatalf("expected env overlay on stdin: %v", p)
	}
	for _, key := range []string{"DEVIN_PROJECT_DIR", "GROK_SESSION_ID", "KODE_PROJECT_DIR", "CONTINUE_PROJECT_DIR"} {
		t.Setenv(key, "")
	}
	cfg := &Config{Integrations: map[string]IntegrationState{"trae-cn": {Method: "hooks"}}}
	p = map[string]any{"workspace_roots": []any{"example"}}
	if got := claudeHookAgent(cfg, p); got != "" {
		t.Errorf("duplicate Trae hook: %q", got)
	}
	p["cursor_version"] = "1"
	if got := claudeHookAgent(cfg, p); got != "cursor" {
		t.Errorf("expected Cursor to take precedence, got %q", got)
	}
}

func TestChangeCountUnequalLengths(t *testing.T) {
	a, b := "first\na\nb\nlast", "x\na\ny\nb\nz\nb\nx"
	if add, del := diffCount(a, b); add != 5 || del != 2 {
		t.Errorf("expansion: +%d -%d", add, del)
	}
	if add, del := diffCount(b, a); add != 2 || del != 5 {
		t.Errorf("contraction: +%d -%d", add, del)
	}
}
