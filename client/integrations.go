package main

import (
	"bytes"
	_ "embed"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"
)

//go:embed plugin/queue.js
var pluginQueue string

//go:embed plugin/opencode.js
var opencodePlugin string

//go:embed plugin/amp.js
var ampPlugin string

//go:embed plugin/pi.js
var piPlugin string

//go:embed plugin/cline.js
var clinePlugin string

//go:embed plugin/neovate.js
var neovatePlugin string

//go:embed plugin/dsh.mjs
var dshPlugin string

//go:embed plugin/openclaw.js
var openclawPlugin string

//go:embed plugin/hermes.py
var hermesPlugin string

//go:embed plugin/aiderdesk.js
var aiderdeskPlugin string

//go:embed plugin/gptme_hooks.py
var gptmeHooks string

// integration describes how vibetime plugs into one tool.
type integration struct {
	id, label string
	method    string // hooks | plugin | mcp
	detect    func() bool
	install   func(bin string) ([]string, error) // returns touched files
	uninstall func() ([]string, error)
	installed func() bool
	mcp       *mcpTarget // for method=mcp: the tracker; for hooks/plugins only used to remove old --with-mcp entries
	note      string
}

func h(p ...string) string { return filepath.Join(append([]string{homeDir()}, p...)...) }

func xdgConfig(p ...string) string {
	base := os.Getenv("XDG_CONFIG_HOME")
	if base == "" {
		base = h(".config")
	}
	return filepath.Join(append([]string{base}, p...)...)
}

func onPath(names ...string) bool {
	for _, n := range names {
		if _, err := exec.LookPath(n); err == nil {
			return true
		}
	}
	return false
}

func anyExists(paths ...string) bool {
	for _, p := range paths {
		if exists(p) {
			return true
		}
	}
	return false
}

func vscodeUserDir(product string) string {
	switch runtime.GOOS {
	case "darwin":
		return h("Library", "Application Support", product, "User")
	case "windows":
		if ad := os.Getenv("APPDATA"); ad != "" {
			return filepath.Join(ad, product, "User")
		}
	}
	return xdgConfig(product, "User")
}

func quoteBin(bin string) string {
	if strings.ContainsAny(bin, " \t&()'") {
		return `"` + bin + `"`
	}
	return bin
}

func hookCmd(bin, agent, event string) string {
	return fmt.Sprintf("%s hook %s --event %s", quoteBin(bin), agent, event)
}

func isOurs(cmd string) bool {
	return strings.Contains(cmd, "vibetime") && strings.Contains(cmd, " hook ")
}

// Back up the exact bytes we parsed, without reopening the settings file.
func backup(path string, b []byte) {
	if b == nil {
		return
	}
	name := strings.NewReplacer("/", "_", "\\", "_", ":", "").Replace(strings.TrimPrefix(path, homeDir()))
	dst := vtPath("backups", fmt.Sprintf("%s.%s.bak", strings.Trim(name, "_."), time.Now().Format("20060102-150405")))
	_ = os.MkdirAll(filepath.Dir(dst), 0o700)
	_ = os.WriteFile(dst, b, 0o600)
}

// editJSON loads (or creates) a JSON/JSONC object file, applies fn and writes it back
// atomically when something changed. The original is backed up first.
func editJSON(path string, fn func(root *OMap) bool) error {
	root := newOMap()
	var orig []byte
	if b, err := os.ReadFile(path); err == nil {
		orig = b
		v, err := parseOrdered(b)
		if err != nil {
			return fmt.Errorf("%s: %v (fix the file or remove it)", path, err)
		}
		if o, ok := v.(*OMap); ok {
			root = o
		} else {
			return fmt.Errorf("%s: top level is not an object", path)
		}
	} else if !os.IsNotExist(err) {
		return err
	}
	if !fn(root) {
		return nil
	}
	out := marshalOrdered(root)
	if orig != nil && bytes.Equal(bytes.TrimSpace(out), bytes.TrimSpace(orig)) {
		return nil // already up to date
	}
	backup(path, orig)
	return writeFileAtomic(path, out, 0o644)
}

// ---------------------------------------------------------------- hook styles

// Hook files contain either a top-level event map or a nested "hooks" object.
// Resolve the path lazily: some agents choose their settings file at setup time.
type jsonHookFile struct {
	path       func() string
	key        string
	versionKey string // optional; insert version 1 only when missing
}

func nestedHooks(path string) jsonHookFile {
	return jsonHookFile{path: func() string { return path }, key: "hooks"}
}

func (f jsonHookFile) versioned(key string) jsonHookFile {
	f.versionKey = key
	return f
}

func (f jsonHookFile) handlers(add func(hooks *OMap, bin string)) integrationFns {
	install := func(bin string) ([]string, error) {
		path := f.path()
		err := editJSON(path, func(root *OMap) bool {
			if f.versionKey != "" {
				if _, ok := root.Get(f.versionKey); !ok {
					root.Set(f.versionKey, 1)
				}
			}
			hooks := root
			if f.key != "" {
				hooks = root.Obj(f.key)
			}
			removeClaudeStyle(hooks)
			add(hooks, bin)
			return true
		})
		return []string{path}, err
	}
	uninstall := func() ([]string, error) {
		path := f.path()
		if !exists(path) {
			return nil, nil
		}
		return []string{path}, editJSON(path, func(root *OMap) bool {
			if f.key == "" {
				return removeClaudeStyle(root)
			}
			v, _ := root.Get(f.key)
			hooks, ok := v.(*OMap)
			if !ok || !removeClaudeStyle(hooks) {
				return false
			}
			if hooks.Len() == 0 {
				root.Delete(f.key)
			}
			return true
		})
	}
	return integrationFns{install, uninstall, func() bool { return fileHasOurHook(f.path()) }}
}

// Claude-style: {"hooks": {"Event": [{"matcher": "*", "hooks": [{"type": "command", ...}]}]}}
func claudeStyle(path, agent string, events []string, matcherEvents map[string]bool,
	handler func(event, cmd string) *OMap) integrationFns {
	return nestedHooks(path).grouped(agent, events, matcherEvents, handler)
}

func (f jsonHookFile) grouped(agent string, events []string, matcherEvents map[string]bool,
	handler func(event, cmd string) *OMap) integrationFns {
	return f.handlers(func(hooks *OMap, bin string) {
		for _, ev := range events {
			group := newOMap()
			if matcherEvents[ev] {
				group.Set("matcher", "*")
			}
			group.Set("hooks", []any{handler(ev, hookCmd(bin, agent, ev))})
			hooks.Set(ev, append(hooks.Arr(ev), group))
		}
	})
}

// Flat hook lists (Cursor, Windsurf, Mastra): {"event": [{"command": "..."}]}.
func (f jsonHookFile) flat(agent string, events []string, handler func(cmd string) *OMap) integrationFns {
	return f.handlers(func(hooks *OMap, bin string) {
		for _, ev := range events {
			hooks.Set(ev, append(hooks.Arr(ev), handler(hookCmd(bin, agent, ev))))
		}
	})
}

type integrationFns struct {
	install   func(bin string) ([]string, error)
	uninstall func() ([]string, error)
	installed func() bool
}

func fileHasOurHook(path string) bool {
	b, err := os.ReadFile(path)
	return err == nil && isOurs(string(b))
}

// removeClaudeStyle drops our handlers (and groups left empty) from every event.
func removeClaudeStyle(hooks *OMap) bool {
	changed := false
	for _, ev := range append([]string(nil), hooks.keys...) {
		arr := hooks.Arr(ev)
		if arr == nil {
			continue
		}
		var keep []any
		for _, g := range arr {
			go_, ok := g.(*OMap)
			if !ok {
				keep = append(keep, g)
				continue
			}
			if isOurs(go_.Str("command")) || isOurs(go_.Str("bash")) { // flat handler lists
				changed = true
				continue
			}
			inner := go_.Arr("hooks")
			if inner == nil {
				keep = append(keep, g)
				continue
			}
			var innerKeep []any
			for _, hh := range inner {
				if ho, ok := hh.(*OMap); ok && isOurs(ho.Str("command")) {
					changed = true
					continue
				}
				innerKeep = append(innerKeep, hh)
			}
			if len(innerKeep) == 0 {
				continue
			}
			go_.Set("hooks", innerKeep)
			keep = append(keep, go_)
		}
		if len(keep) == 0 {
			hooks.Delete(ev)
		} else {
			hooks.Set(ev, keep)
		}
	}
	return changed
}

// ---------------------------------------------------------------- MCP targets

type mcpTarget struct {
	path  string
	key   string // mcpServers | servers
	entry func(bin, agent string) *OMap
	cli   bool // claude: use `claude mcp add`
	toml  bool // codex: config.toml
}

func stdEntry(bin, agent string) *OMap {
	return obj("command", bin, "args", []any{"mcp", "--agent", agent})
}

func typedEntry(t string) func(bin, agent string) *OMap {
	return func(bin, agent string) *OMap {
		return obj("type", t, "command", bin, "args", []any{"mcp", "--agent", agent})
	}
}

func (m *mcpTarget) install(bin, agent string) (string, error) {
	switch {
	case m.cli:
		_ = exec.Command("claude", "mcp", "remove", "-s", "user", "vibetime").Run()
		out, err := exec.Command("claude", "mcp", "add", "-s", "user", "vibetime", "--", bin, "mcp", "--agent", agent).CombinedOutput()
		if err != nil {
			return "", fmt.Errorf("claude mcp add: %v: %s", err, truncate(string(out), 200))
		}
		return "claude mcp (user scope)", nil
	case m.toml:
		b, _ := os.ReadFile(m.path)
		text := removeTomlTable(string(b), "mcp_servers.vibetime")
		if text != "" && !strings.HasSuffix(text, "\n") {
			text += "\n"
		}
		text += fmt.Sprintf("\n[mcp_servers.vibetime]\ncommand = %q\nargs = [\"mcp\", \"--agent\", %q]\n", bin, agent)
		if text == string(b) {
			return m.path, nil
		}
		backup(m.path, b)
		return m.path, writeFileAtomic(m.path, []byte(text), 0o644)
	}
	return m.path, editJSON(m.path, func(root *OMap) bool {
		if m.entry == nil { // Xum: "name": "shell command"
			root.Obj(m.key).Set("vibetime", fmt.Sprintf("%s mcp --agent %s", quoteBin(bin), agent))
		} else {
			root.Obj(m.key).Set("vibetime", m.entry(bin, agent))
		}
		return true
	})
}

func (m *mcpTarget) uninstall() error {
	switch {
	case m.cli:
		if onPath("claude") {
			_ = exec.Command("claude", "mcp", "remove", "-s", "user", "vibetime").Run()
		}
		return nil
	case m.toml:
		b, err := os.ReadFile(m.path)
		if err != nil {
			return nil
		}
		if t := removeTomlTable(string(b), "mcp_servers.vibetime"); t != string(b) {
			backup(m.path, b)
			return writeFileAtomic(m.path, []byte(t), 0o644)
		}
		return nil
	}
	if !exists(m.path) {
		return nil
	}
	return editJSON(m.path, func(root *OMap) bool {
		v, ok := root.Get(m.key)
		servers, _ := v.(*OMap)
		if !ok || servers == nil {
			return false
		}
		if _, ok := servers.Get("vibetime"); !ok {
			return false
		}
		servers.Delete("vibetime")
		if servers.Len() == 0 {
			root.Delete(m.key)
		}
		return true
	})
}

func (m *mcpTarget) present() bool {
	if m.cli {
		b, err := os.ReadFile(h(".claude.json"))
		return err == nil && strings.Contains(string(b), `"vibetime"`)
	}
	b, err := os.ReadFile(m.path)
	return err == nil && strings.Contains(string(b), "vibetime")
}

var tomlHeader = regexp.MustCompile(`(?m)^\s*\[`)

func removeTomlTable(text, table string) string {
	lines := strings.Split(text, "\n")
	var out []string
	skip := false
	for _, l := range lines {
		t := strings.TrimSpace(l)
		if tomlHeader.MatchString(l) {
			skip = t == "["+table+"]" || strings.HasPrefix(t, "["+table+".")
		}
		if !skip {
			out = append(out, l)
		}
	}
	return strings.TrimRight(strings.Join(out, "\n"), "\n") + func() string {
		if text == "" {
			return ""
		}
		return "\n"
	}()
}

// ---------------------------------------------------------------- plugin files

// writeGeneratedFile avoids replacing identical plugin files on every setup.
func writeGeneratedFile(path string, data []byte) error {
	if old, err := os.ReadFile(path); err == nil && bytes.Equal(old, data) {
		return nil
	}
	return writeFileAtomic(path, data, 0o644)
}

func pluginFns(dir func() string, agent string) integrationFns {
	return pluginFileFns(dir, "vibetime.js", opencodePlugin, agent)
}

func pluginFileFns(dir func() string, name, template, agent string) integrationFns {
	file := func() string { return filepath.Join(dir(), name) }
	install := func(bin string) ([]string, error) {
		// Inline the shared queue so plugins still install as a single standalone file.
		src := strings.NewReplacer("__VIBETIME_BIN__", jsString(bin), "__VIBETIME_AGENT__", jsString(agent),
			"__VIBETIME_VERSION__", jsString(Version), "// __VIBETIME_QUEUE__", pluginQueue).Replace(template)
		path := file() // resolving the OpenCode path runs opencode --version
		return []string{path}, writeGeneratedFile(path, []byte(src))
	}
	uninstall := func() ([]string, error) {
		path := file()
		if !exists(path) {
			return nil, nil
		}
		return []string{path}, os.Remove(path)
	}
	return integrationFns{install, uninstall, func() bool { return exists(file()) }}
}

func jsString(s string) string {
	return strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(s)
}

func opencodePluginDir() string {
	dir := xdgConfig("opencode")
	// OpenCode 1.x discovers `plugin/`, 2.x `plugins/`
	if out, err := exec.Command("opencode", "--version").Output(); err == nil {
		v := strings.TrimPrefix(strings.TrimSpace(string(out)), "opencode ")
		v = strings.TrimPrefix(v, "v")
		if strings.HasPrefix(v, "0.") || strings.HasPrefix(v, "1.") {
			return filepath.Join(dir, "plugin")
		}
	}
	return filepath.Join(dir, "plugins")
}

// ---------------------------------------------------------------- registry

var standardHookEvents = []string{"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"}

func plainHandler(_, cmd string) *OMap {
	return obj("type", "command", "command", cmd, "timeout", 15)
}

func allIntegrations() []*integration {
	var list []*integration
	add := func(i *integration, f integrationFns) {
		i.install, i.uninstall, i.installed = f.install, f.uninstall, f.installed
		list = append(list, i)
	}
	claudeHandler := func(ev, cmd string) *OMap {
		o := obj("type", "command", "command", cmd, "timeout", 15)
		if ev != "SessionEnd" {
			o.Set("async", true) // never slow the agent down
		}
		return o
	}

	add(&integration{id: "claude-code", label: "Claude Code", method: "hooks",
		detect: func() bool { return onPath("claude") || exists(h(".claude")) },
		mcp:    &mcpTarget{cli: true}},
		claudeStyle(h(".claude", "settings.json"), "claude-code",
			[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SubagentStop", "SessionEnd"},
			map[string]bool{"PostToolUse": true, "PostToolUseFailure": true}, claudeHandler))

	add(&integration{id: "codex", label: "Codex CLI", method: "hooks",
		detect: func() bool { return onPath("codex") || exists(h(".codex")) },
		mcp:    &mcpTarget{toml: true, path: h(".codex", "config.toml")},
		note:   "open Codex once and approve the hooks in /hooks"},
		claudeStyle(h(".codex", "hooks.json"), "codex",
			[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostModelRequest", "Stop", "SessionEnd"},
			map[string]bool{"PostToolUse": true}, plainHandler))

	add(&integration{id: "cursor", label: "Cursor (IDE + CLI)", method: "hooks",
		detect: func() bool { return onPath("cursor-agent", "cursor") || exists(h(".cursor")) },
		mcp:    &mcpTarget{path: h(".cursor", "mcp.json"), key: "mcpServers", entry: stdEntry}},
		nestedHooks(h(".cursor", "hooks.json")).versioned("version").flat("cursor",
			[]string{"sessionStart", "beforeSubmitPrompt", "postToolUse", "afterFileEdit", "stop", "sessionEnd"},
			func(cmd string) *OMap { return obj("command", cmd) }))

	add(&integration{id: "gemini-cli", label: "Gemini CLI", method: "hooks",
		detect: func() bool { return onPath("gemini") || exists(h(".gemini")) },
		mcp:    &mcpTarget{path: h(".gemini", "settings.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".gemini", "settings.json"), "gemini-cli",
			[]string{"SessionStart", "BeforeAgent", "AfterTool", "AfterAgent", "SessionEnd"}, nil,
			func(ev, cmd string) *OMap {
				return obj("name", "vibetime", "type", "command", "command", cmd, "timeout", 10000)
			}))

	agyHooks := h(".gemini", "config", "hooks.json")
	// The Antigravity app, the Antigravity IDE and the agy CLI share one harness and read
	// ~/.gemini/config/hooks.json (named hook groups).
	add(&integration{id: "antigravity", label: "Antigravity (app + IDE + CLI)", method: "hooks",
		detect: func() bool {
			return onPath("agy") || anyExists(h(".gemini", "antigravity-cli"), h(".gemini", "antigravity"), h(".gemini", "config"))
		},
		mcp: &mcpTarget{path: h(".gemini", "config", "mcp_config.json"), key: "mcpServers", entry: stdEntry}},
		integrationFns{
			install: func(bin string) ([]string, error) {
				h := func(ev string) *OMap {
					return obj("type", "command", "command", hookCmd(bin, "antigravity", ev), "timeout", 10)
				}
				err := editJSON(agyHooks, func(root *OMap) bool {
					root.Set("vibetime", obj(
						"PreInvocation", []any{h("PreInvocation")},
						"PostToolUse", []any{obj("matcher", "*", "hooks", []any{h("PostToolUse")})},
						"Stop", []any{h("Stop")},
					))
					return true
				})
				return []string{agyHooks}, err
			},
			uninstall: func() ([]string, error) {
				if !exists(agyHooks) {
					return nil, nil
				}
				return []string{agyHooks}, editJSON(agyHooks, func(root *OMap) bool {
					_, ok := root.Get("vibetime")
					root.Delete("vibetime")
					return ok
				})
			},
			installed: func() bool { return fileHasOurHook(agyHooks) },
		})

	// Copilot CLI, the Copilot app and VS Code (Copilot harness) share ~/.copilot/hooks;
	// `vibetime hook copilot` tells VS Code apart by its extension-host environment.
	copilotFile := filepath.Join(copilotHome(), "hooks", "vibetime.json")
	copilotFns := func(other string) integrationFns {
		return integrationFns{
			install: func(bin string) ([]string, error) {
				hooks := newOMap()
				for _, ev := range standardHookEvents {
					c := hookCmd(bin, "copilot", ev)
					hooks.Set(ev, []any{obj("type", "command", "bash", c, "powershell", "& "+c, "timeoutSec", 15)})
				}
				out := marshalOrdered(obj("version", 1, "hooks", hooks))
				return []string{copilotFile}, writeGeneratedFile(copilotFile, out)
			},
			uninstall: func() ([]string, error) {
				if !exists(copilotFile) {
					return nil, nil
				}
				if st, ok := loadConfig().Integrations[other]; ok && st.Method == "hooks" {
					return nil, nil // still used by the other Copilot surface
				}
				return []string{copilotFile}, os.Remove(copilotFile)
			},
			installed: func() bool { return exists(copilotFile) },
		}
	}
	add(&integration{id: "copilot", label: "GitHub Copilot CLI", method: "hooks",
		detect: func() bool { return onPath("copilot") || exists(copilotHome()) },
		mcp: &mcpTarget{path: filepath.Join(copilotHome(), "mcp-config.json"), key: "mcpServers", entry: func(bin, agent string) *OMap {
			return obj("type", "local", "command", bin, "args", []any{"mcp", "--agent", agent}, "tools", []any{"*"})
		}}},
		copilotFns("vscode"))
	add(&integration{id: "vscode", label: "VS Code (Copilot agent)", method: "hooks",
		detect: func() bool { return exists(vscodeUserDir("Code")) || exists(vscodeUserDir("Code - Insiders")) },
		mcp:    &mcpTarget{path: filepath.Join(vscodeUserDir("Code"), "mcp.json"), key: "servers", entry: typedEntry("stdio")},
		note:   "VS Code picks up ~/.copilot/hooks in Copilot sessions (hooks are in preview)"},
		copilotFns("copilot"))

	add(&integration{id: "windsurf", label: "Windsurf / Devin Desktop", method: "hooks",
		detect: func() bool { return exists(h(".codeium", "windsurf")) || onPath("windsurf") },
		mcp:    &mcpTarget{path: h(".codeium", "windsurf", "mcp_config.json"), key: "mcpServers", entry: stdEntry}},
		nestedHooks(h(".codeium", "windsurf", "hooks.json")).flat("windsurf",
			[]string{"pre_user_prompt", "post_read_code", "post_write_code", "post_run_command", "post_mcp_tool_use", "post_cascade_response"},
			func(cmd string) *OMap { return obj("command", cmd, "show_output", false) }))

	add(&integration{id: "opencode", label: "OpenCode", method: "plugin",
		detect: func() bool { return onPath("opencode") || exists(xdgConfig("opencode")) },
		note:   "picked up automatically (restart `opencode` if it is running)"},
		pluginFns(opencodePluginDir, "opencode"))

	// OpenCode forks from config.json: "opencode_forks": ["name"] -> ~/.config/<name>/plugins
	for _, name := range loadConfig().forks() {
		add(&integration{id: name, label: name, method: "plugin",
			detect: func() bool { return onPath(name) || exists(xdgConfig(name)) }},
			pluginFns(func() string { return xdgConfig(name, "plugins") }, name))
	}

	// ------------------------------------------------ Claude-compatible hook systems
	msHandler := func(ev, cmd string) *OMap { return obj("type", "command", "command", cmd, "timeout", 15000) }
	claudeEvents := []string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd"}

	add(&integration{id: "qwen-code", label: "Qwen Code", method: "hooks",
		detect: func() bool { return onPath("qwen") || exists(h(".qwen")) },
		mcp:    &mcpTarget{path: h(".qwen", "settings.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".qwen", "settings.json"), "qwen-code", claudeEvents, nil, claudeHandler))

	// Droid reads ~/.factory/hooks.json, or the `hooks` key of settings.json when it is absent.
	factoryPath := func() string {
		if hj := h(".factory", "hooks.json"); exists(hj) || !fileHasKey(h(".factory", "settings.json"), "hooks") {
			return hj
		}
		return h(".factory", "settings.json")
	}
	factoryKey := ""
	if factoryPath() != h(".factory", "hooks.json") {
		factoryKey = "hooks"
	}
	add(&integration{id: "factory-droid", label: "Factory Droid", method: "hooks",
		detect: func() bool { return onPath("droid") || exists(h(".factory")) },
		mcp:    &mcpTarget{path: h(".factory", "mcp.json"), key: "mcpServers", entry: typedEntry("stdio")}},
		jsonHookFile{path: factoryPath, key: factoryKey}.grouped("factory-droid",
			standardHookEvents, nil, plainHandler))

	add(&integration{id: "augment", label: "Augment (Auggie CLI + IDE)", method: "hooks",
		detect: func() bool { return onPath("auggie") || exists(h(".augment")) },
		mcp:    &mcpTarget{path: h(".augment", "settings.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".augment", "settings.json"), "augment",
			[]string{"SessionStart", "PromptSubmit", "PostToolUse", "Stop", "SessionEnd"}, nil, msHandler))

	add(&integration{id: "qoder", label: "Qoder (CLI + IDE)", method: "hooks",
		// Qoder IDE and its JetBrains plugin read the same hooks from ~/.qoder/settings.json.
		detect: func() bool {
			return exists(h(".qoder")) || onPath("qodercli") || exists(h(".local", "bin", "qodercli")) || exists(h(".qoder", "bin", "qodercli"))
		},
		mcp: &mcpTarget{path: h(".qoder", "settings.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".qoder", "settings.json"), "qoder", claudeEvents, nil, claudeHandler))

	add(&integration{id: "codebuddy", label: "CodeBuddy Code", method: "hooks",
		detect: func() bool { return onPath("codebuddy", "cbc") || exists(h(".codebuddy")) },
		mcp:    &mcpTarget{path: h(".codebuddy", ".mcp.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".codebuddy", "settings.json"), "codebuddy", claudeEvents, nil, plainHandler))

	add(&integration{id: "letta", label: "Letta Code", method: "hooks",
		detect: func() bool { return onPath("letta") || exists(h(".letta")) }},
		claudeStyle(h(".letta", "settings.json"), "letta", claudeEvents,
			map[string]bool{"PostToolUse": true, "PostToolUseFailure": true}, msHandler))

	// Grok CLI matchers are exact tool names: no matcher = every tool.
	add(&integration{id: "grok-cli", label: "Grok CLI", method: "hooks",
		detect: func() bool { return onPath("grok") || exists(h(".grok")) }},
		claudeStyle(h(".grok", "user-settings.json"), "grok-cli",
			append(claudeEvents, "StopFailure"), nil, plainHandler))

	// Crush: flat {"hooks": {"Event": [{"command": ...}]}} in the global crush.json.
	add(&integration{id: "crush", label: "Crush", method: "hooks",
		detect: func() bool { return onPath("crush") || exists(crushConfigDir()) }},
		nestedHooks(filepath.Join(crushConfigDir(), "crush.json")).flat("crush",
			[]string{"SessionStart", "TurnStart", "PostToolUse", "PostToolUseFailure", "TurnEnd", "StopFailure", "SessionEnd"},
			func(cmd string) *OMap { return obj("name", "vibetime", "command", cmd, "timeout", 10) }))

	add(&integration{id: "mistral-vibe", label: "Mistral Vibe", method: "hooks",
		detect: func() bool {
			return onPath("vibe") && exists(vibeHome()) || exists(filepath.Join(vibeHome(), "config.toml"))
		}},
		vibeHookFns())

	// Kiro CLI (v3) and Kiro IDE 1.x share global hooks in ~/.kiro/hooks/*.json: one file, the hook
	// tells the IDE from the CLI by the editor extension host (see cmdHook).
	kiroHooks := h(".kiro", "hooks", "vibetime.json")
	kiroFns := integrationFns{
		install: func(bin string) ([]string, error) {
			var hooks []any
			for _, ev := range standardHookEvents {
				hooks = append(hooks, obj("name", "vibetime "+ev, "trigger", ev,
					"action", obj("type", "command", "command", hookCmd(bin, "kiro-cli", ev)), "timeout", 10))
			}
			out := marshalOrdered(obj("version", "v1", "hooks", hooks))
			return []string{kiroHooks}, writeGeneratedFile(kiroHooks, out)
		},
		uninstall: func() ([]string, error) {
			if !exists(kiroHooks) {
				return nil, nil
			}
			return []string{kiroHooks}, os.Remove(kiroHooks)
		},
		installed: func() bool { return exists(kiroHooks) },
	}
	add(&integration{id: "kiro-cli", label: "Kiro CLI", method: "hooks",
		detect: func() bool { return onPath("kiro-cli") }}, kiroFns)
	add(&integration{id: "kiro", label: "Kiro IDE", method: "hooks",
		detect: func() bool { return exists(vscodeUserDir("Kiro")) || onPath("kiro") },
		mcp:    &mcpTarget{path: h(".kiro", "settings", "mcp.json"), key: "mcpServers", entry: stdEntry},
		note:   "Kiro IDE 1.0+ loads ~/.kiro/hooks; restart Kiro"}, kiroFns)

	// ------------------------------------------------ JS/TS plugin systems
	add(&integration{id: "kilo", label: "Kilo Code (CLI + IDE)", method: "plugin",
		detect: func() bool { return onPath("kilo", "kilocode") || exists(xdgConfig("kilo")) },
		note:   "restart Kilo (CLI or the VS Code / JetBrains extension) to load the plugin"},
		pluginFns(func() string { return xdgConfig("kilo", "plugin") }, "kilo"))

	add(&integration{id: "amp", label: "Amp", method: "plugin",
		detect: func() bool { return onPath("amp") || exists(xdgConfig("amp")) },
		note:   "restart Amp to load ~/.config/amp/plugins/vibetime.ts"},
		pluginFileFns(func() string { return xdgConfig("amp", "plugins") }, "vibetime.ts", ampPlugin, "amp"))

	add(&integration{id: "pi", label: "Pi coding agent", method: "plugin",
		detect: func() bool {
			return onPath("pi") && exists(piAgentDir()) || exists(filepath.Join(piAgentDir(), "settings.json"))
		}},
		pluginFileFns(func() string { return filepath.Join(piAgentDir(), "extensions") }, "vibetime.js", piPlugin, "pi"))

	add(&integration{id: "cline-cli", label: "Cline CLI / SDK", method: "plugin",
		detect: func() bool { return onPath("cline") || exists(h(".cline")) }},
		pluginFileFns(func() string { return h(".cline", "plugins") }, "vibetime.js", clinePlugin, "cline-cli"))

	// GitLab Duo CLI: a plain hooks connector, no MCP. SessionStart / PreToolUse
	// track live activity; SessionEnd pulls the finished session's transcript
	// (the local archive when the build keeps one, else `duo export`) so prompts,
	// tool files/commands and turn durations all reach the server. duoMCP is kept
	// only to clean up the MCP server older clients installed.
	duoHooks := h(".gitlab", "duo", "hooks.json")
	duoMCP := &mcpTarget{path: h(".gitlab", "duo", "mcp.json"), key: "mcpServers", entry: typedEntry("stdio")}
	add(&integration{id: "gitlab-duo", label: "GitLab Duo CLI", method: "hooks",
		detect: func() bool { return onPath("duo") || exists(h(".gitlab", "duo")) }, mcp: duoMCP,
		note: "hooks connector; the finished session is read back at SessionEnd (no MCP)"},
		claudeStyle(duoHooks, "gitlab-duo", []string{"SessionStart", "PreToolUse", "SessionEnd"}, nil, plainHandler))

	// MCP-only tools: the MCP server tracks file activity in the workspace.
	mcpOnly := func(id, label string, detect func() bool, t *mcpTarget) {
		add(&integration{id: id, label: label, method: "mcp", detect: detect, mcp: t},
			integrationFns{
				install: func(bin string) ([]string, error) {
					p, err := t.install(bin, id)
					return []string{p}, err
				},
				uninstall: func() ([]string, error) { return []string{t.path}, t.uninstall() },
				installed: t.present,
			})
	}
	clineDir := filepath.Join(vscodeUserDir("Code"), "globalStorage", "saoudrizwan.claude-dev")
	add(&integration{id: "cline", label: "Cline", method: "hooks",
		detect: func() bool { return exists(clineDir) || exists(filepath.Join(documentsDir(), "Cline")) },
		mcp:    &mcpTarget{path: filepath.Join(clineDir, "settings", "cline_mcp_settings.json"), key: "mcpServers", entry: stdEntry},
		note:   "global hook scripts in Documents/Cline/Hooks"},
		clineHookFns(func() string { return filepath.Join(documentsDir(), "Cline", "Hooks") }))
	rooDir := filepath.Join(vscodeUserDir("Code"), "globalStorage", "rooveterinaryinc.roo-cline")
	mcpOnly("roo-code", "Roo Code", func() bool { return exists(rooDir) },
		&mcpTarget{path: filepath.Join(rooDir, "settings", "mcp_settings.json"), key: "mcpServers", entry: stdEntry})
	// Zoo Code: community continuation of Roo Code (same McpHub, own globalStorage id). No hooks.
	zooDir := filepath.Join(vscodeUserDir("Code"), "globalStorage", "zoocodeorganization.zoo-code")
	mcpOnly("zoo-code", "Zoo Code", func() bool { return exists(zooDir) },
		&mcpTarget{path: filepath.Join(zooDir, "settings", "mcp_settings.json"), key: "mcpServers", entry: stdEntry})
	// Junie CLI: Claude-style hooks in ~/.junie/config.json (no PostToolUse yet: PreToolUse, async);
	// the IDE plugin keeps the MCP tracker. Never hook PermissionRequest: exit 0 there auto-approves.
	junieMCP := &mcpTarget{path: h(".junie", "mcp", "mcp.json"), key: "mcpServers", entry: stdEntry}
	add(&integration{id: "junie", label: "JetBrains Junie", method: "hooks",
		detect: func() bool { return exists(h(".junie")) || onPath("junie") }, mcp: junieMCP,
		note: "CLI: hooks (EAP builds); IDE plugin: MCP"},
		withMCP("junie", claudeStyle(h(".junie", "config.json"), "junie",
			[]string{"SessionStart", "UserPromptSubmit", "PreToolUse", "Stop", "StopFailure", "SessionEnd"}, nil,
			func(ev, cmd string) *OMap {
				o := obj("type", "command", "command", cmd, "timeout", 10)
				if ev != "SessionEnd" {
					o.Set("async", true)
				}
				return o
			}), junieMCP))
	extraIntegrations(add, mcpOnly)
	return list
}

func findIntegration(id string) *integration {
	for _, i := range allIntegrations() {
		if i.id == id {
			return i
		}
	}
	return nil
}

func copilotHome() string { return envHome("COPILOT_HOME", ".copilot") }

func crushConfigDir() string {
	if runtime.GOOS == "windows" && os.Getenv("XDG_CONFIG_HOME") == "" {
		if la := os.Getenv("LOCALAPPDATA"); la != "" {
			return filepath.Join(la, "crush")
		}
	}
	return xdgConfig("crush")
}

func vibeHome() string { return envHome("VIBE_HOME", ".vibe") }

func piAgentDir() string { return envHome("PI_CODING_AGENT_DIR", ".pi", "agent") }

// fileHasKey reports whether a JSON(C) object file has a top-level key.
func fileHasKey(path, key string) bool {
	b, err := os.ReadFile(path)
	if err != nil {
		return false
	}
	v, err := parseOrdered(b)
	if err != nil {
		return false
	}
	o, ok := v.(*OMap)
	if !ok {
		return false
	}
	_, ok = o.Get(key)
	return ok
}

// ---------------------------------------------------------------- Mistral Vibe

// Mistral Vibe: [[hooks]] tables in ~/.vibe/hooks.toml (post_tool + post_agent).
func vibeHookFns() integrationFns {
	return tomlHookFns(func() string { return filepath.Join(vibeHome(), "hooks.toml") }, true, func(bin string) string {
		return fmt.Sprintf("[[hooks]]\nname = \"vibetime-post-tool\"\ntype = \"post_tool\"\ncommand = %s\ntimeout = 10.0\n\n"+
			"[[hooks]]\nname = \"vibetime-post-agent\"\ntype = \"post_agent\"\nmatch = \"main\"\ncommand = %s\ntimeout = 10.0\n",
			tomlString(hookCmd(bin, "mistral-vibe", "post_tool")), tomlString(hookCmd(bin, "mistral-vibe", "post_agent")))
	})
}

// removeVibeHooks drops [[hooks]] tables whose command is ours.
func removeVibeHooks(text string) string {
	if text == "" {
		return ""
	}
	lines := strings.Split(text, "\n")
	var out, block []string
	flush := func() {
		ours := false
		for _, l := range block {
			if t := strings.TrimSpace(l); strings.HasPrefix(t, "command") && isOurs(t) {
				ours = true
			}
		}
		if !ours {
			out = append(out, block...)
		} else {
			for len(out) > 0 && strings.TrimSpace(out[len(out)-1]) == "" {
				out = out[:len(out)-1]
			}
		}
		block = nil
	}
	for _, l := range lines {
		if tomlHeader.MatchString(l) {
			flush()
		}
		block = append(block, l)
	}
	flush()
	return strings.TrimRight(strings.Join(out, "\n"), "\n") + "\n"
}

func tomlString(s string) string {
	return `"` + strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(s) + `"`
}
