package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

// More tools: hook systems found in newer agents, plus MCP-only editors and apps
// (the MCP server tracks file activity in the workspace while the agent runs).

type addFn func(*integration, integrationFns)
type mcpOnlyFn func(id, label string, detect func() bool, t *mcpTarget)

func extraIntegrations(add addFn, mcpOnly mcpOnlyFn) {
	post := map[string]bool{"PostToolUse": true}

	// DeepSeek Harness (dsh): a native Cordis plugin next to $DSH_HOME/cordis.patch.yml, mounted
	// machine-wide by a managed row in that patch file (all profiles).
	add(&integration{id: "deepseek-harness", label: "DeepSeek Harness", method: "plugin",
		detect: func() bool { return onPath("dsh") || exists(dshHome()) }},
		dshFns(pluginFileFns(dshHome, "vibetime-dsh.mjs", dshPlugin, "deepseek-harness")))

	// oh-my-pi (omp): Pi-compatible extension API, user extensions in ~/.omp/agent/extensions.
	add(&integration{id: "oh-my-pi", label: "oh-my-pi", method: "plugin",
		detect: func() bool { return onPath("omp") || exists(h(".omp")) }},
		pluginFileFns(func() string { return h(".omp", "agent", "extensions") }, "vibetime.js", piPlugin, "oh-my-pi"))

	// Open Interpreter (Codex fork): Codex-format hooks.json in $INTERPRETER_HOME.
	add(&integration{id: "open-interpreter", label: "Open Interpreter", method: "hooks",
		detect: func() bool { return onPath("interpreter") || exists(interpreterHome()) },
		mcp:    &mcpTarget{toml: true, path: filepath.Join(interpreterHome(), "config.toml")},
		note:   "open Open Interpreter once and approve the hooks in /hooks"},
		claudeStyle(filepath.Join(interpreterHome(), "hooks.json"), "open-interpreter",
			standardHookEvents, post, plainHandler))

	// DeepSeek Reasonix: flat hook lists in <Reasonix home>/settings.json, camelCase payload.
	add(&integration{id: "reasonix", label: "DeepSeek Reasonix", method: "hooks",
		detect: func() bool { return onPath("reasonix") || exists(reasonixHome()) }},
		nestedHooks(filepath.Join(reasonixHome(), "settings.json")).flat("reasonix",
			standardHookEvents,
			func(cmd string) *OMap { return obj("command", cmd, "description", "vibetime", "timeout", 15000) }))

	// DeepCode (HKUDS): Claude-format user hooks in ~/.deepcode/hooks.json.
	add(&integration{id: "deepcode", label: "DeepCode", method: "hooks",
		detect: func() bool { return onPath("deepcode") || exists(h(".deepcode")) }},
		claudeStyle(h(".deepcode", "hooks.json"), "deepcode",
			standardHookEvents, post, plainHandler))

	// OpenHarness (oh): snake_case events in settings.json; payload arrives in
	// $OPENHARNESS_HOOK_PAYLOAD (cmdHook reads it), so --event carries the Claude name.
	add(&integration{id: "openharness", label: "OpenHarness", method: "hooks",
		detect: func() bool { return onPath("openharness") || exists(openharnessHome()) }},
		snakeHooksFns(filepath.Join(openharnessHome(), "settings.json"), "openharness"))

	// jcode: [hooks] commands in ~/.jcode/config.toml; payload in $JCODE_HOOK_PAYLOAD.
	add(&integration{id: "jcode", label: "jcode", method: "hooks",
		detect: func() bool { return onPath("jcode") || exists(jcodeHome()) }},
		jcodeFns(filepath.Join(jcodeHome(), "config.toml")))

	// OpenClaw: native Gateway plugin loaded from plugins.load.paths, with conversation-hook
	// access (before_agent_run / agent_end) granted in openclaw.json.
	add(&integration{id: "openclaw", label: "OpenClaw", method: "plugin",
		detect: func() bool { return onPath("openclaw") || exists(openclawState()) },
		note:   "restart the OpenClaw Gateway if hot reload is off (`openclaw gateway restart`)"},
		openclawFns())

	// Codewhale (ex DeepSeek TUI): [[hooks.hooks]] in $CODEWHALE_HOME/config.toml, DEEPSEEK_* env.
	add(&integration{id: "codewhale", label: "Codewhale", method: "hooks",
		detect: func() bool { return onPath("codewhale", "codew") || exists(codewhaleHome()) }},
		codewhaleFns(filepath.Join(codewhaleHome(), "config.toml")))

	// Claurst (Claude Code in Rust): Claude-format top-level "hooks" in its settings.json.
	add(&integration{id: "claurst", label: "Claurst", method: "hooks",
		detect: func() bool { return onPath("claurst") || exists(claurstHome()) }},
		claudeStyle(filepath.Join(claurstHome(), "settings.json"), "claurst",
			standardHookEvents, post, plainHandler))

	// Qoder CN: the China build of Qoder, same hooks under ~/.qoder-cn.
	add(&integration{id: "qoder-cn", label: "Qoder CN", method: "hooks",
		detect: func() bool { return exists(h(".qoder-cn")) }},
		claudeStyle(h(".qoder-cn", "settings.json"), "qoder-cn",
			standardHookEvents, nil, plainHandler))

	// MiMo Code (Xiaomi, OpenCode fork): OpenCode plugin in ~/.config/mimocode/plugins.
	add(&integration{id: "mimo-code", label: "MiMo Code", method: "plugin",
		detect: func() bool { return onPath("mimo") || exists(xdgConfig("mimocode")) }},
		pluginFns(func() string { return xdgConfig("mimocode", "plugins") }, "mimo-code"))

	// Every Code (Codex fork): hooks are per-project only, so MCP in ~/.code/config.toml.
	mcpOnly("every-code", "Every Code", func() bool { return exists(filepath.Join(everyCodeHome(), "config.toml")) },
		&mcpTarget{toml: true, path: filepath.Join(everyCodeHome(), "config.toml")})

	// Xum (ex Mux, coder/mux): an executable ~/.xum/tool_post runs after every tool (trusted
	// projects only, tool data in XUM_TOOL* env vars) + MCP for the session itself. Both share
	// the session of the Xum process (hostSession).
	xumMCP := &mcpTarget{path: h(".xum", "mcp.jsonc"), key: "servers"}
	add(&integration{id: "xum", label: "Xum (Mux)", method: "hooks",
		detect: func() bool { return onPath("xum", "mux") || exists(h(".xum")) || exists(h(".mux")) }},
		withMCP("xum", scriptHookFns(h(".xum", "tool_post"), "xum", "PostToolUse"), xumMCP))

	// Claw Code: Claude-format hooks, but only tool events (PreToolUse/PostToolUse/PostToolUseFailure)
	// without a session id or cwd. Tools come from the hooks, the session from MCP; both are keyed
	// by the Claw process (hostSession).
	clawSettings := filepath.Join(clawHome(), "settings.json")
	add(&integration{id: "claw-code", label: "Claw Code", method: "hooks",
		detect: func() bool { return onPath("claw") || exists(clawHome()) }},
		withMCP("claw-code", claudeStyle(clawSettings, "claw-code", []string{"PostToolUse", "PostToolUseFailure"}, nil, plainHandler),
			&mcpTarget{path: clawSettings, key: "mcpServers", entry: stdEntry}))

	// Devin for Terminal (CLI + Desktop): Claude-format "hooks" in the user config.
	// Devin also runs ~/.claude/settings.json hooks; `vibetime hook claude-code`
	// recognises it by DEVIN_PROJECT_DIR and does not count it twice.
	add(&integration{id: "devin", label: "Devin for Terminal", method: "hooks",
		detect: func() bool { return onPath("devin") || exists(filepath.Dir(devinConfig())) }},
		jsonHookFile{path: devinConfig, key: "hooks"}.grouped("devin",
			standardHookEvents, nil, plainHandler))

	add(&integration{id: "iflow", label: "iFlow CLI", method: "hooks",
		detect: func() bool { return onPath("iflow") || exists(h(".iflow")) },
		mcp:    &mcpTarget{path: h(".iflow", "settings.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".iflow", "settings.json"), "iflow",
			standardHookEvents, post, plainHandler))

	// Snowflake Cortex Code (CoCo CLI + Desktop): global ~/.snowflake/cortex/hooks.json.
	cortex := h(".snowflake", "cortex")
	add(&integration{id: "cortex-code", label: "Cortex Code (CoCo)", method: "hooks",
		detect: func() bool { return exists(cortex) || onPath("cortex") && exists(h(".snowflake")) },
		mcp:    &mcpTarget{path: filepath.Join(cortex, "mcp.json"), key: "mcpServers", entry: typedEntry("stdio")}},
		claudeStyle(filepath.Join(cortex, "hooks.json"), "cortex-code",
			standardHookEvents, post, plainHandler))

	// Tabnine CLI (Gemini CLI based): ~/.tabnine/agent/settings.json.
	add(&integration{id: "tabnine", label: "Tabnine CLI", method: "hooks",
		detect: func() bool { return onPath("tabnine") || exists(h(".tabnine", "agent")) },
		mcp:    &mcpTarget{path: h(".tabnine", "agent", "settings.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".tabnine", "agent", "settings.json"), "tabnine",
			[]string{"SessionStart", "BeforeAgent", "AfterTool", "AfterAgent", "SessionEnd"}, nil,
			func(ev, cmd string) *OMap {
				return obj("name", "vibetime", "type", "command", "command", cmd, "timeout", 10000)
			}))

	// Firebender (Android Studio / JetBrains): Cursor-like ~/.firebender/hooks.json.
	add(&integration{id: "firebender", label: "Firebender", method: "hooks",
		detect: func() bool { return exists(h(".firebender")) }},
		nestedHooks(h(".firebender", "hooks.json")).versioned("version").flat("firebender",
			[]string{"sessionStart", "postToolUse", "afterFileEdit", "stop", "sessionEnd"},
			func(cmd string) *OMap { return obj("command", cmd) }))

	// Kimi Code CLI: [[hooks]] tables in config.toml.
	add(&integration{id: "kimi-cli", label: "Kimi Code CLI", method: "hooks",
		detect: func() bool { return onPath("kimi") || exists(h(".kimi-code")) || exists(h(".kimi", "config.toml")) }},
		tomlHookFns(func() string { return filepath.Join(kimiHome(), "config.toml") }, false, func(bin string) string {
			var b strings.Builder
			for _, ev := range []string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "StopFailure", "SessionEnd"} {
				fmt.Fprintf(&b, "[[hooks]]\nevent = %q\ncommand = %s\n\n", ev, tomlString(hookCmd(bin, "kimi-cli", ev)))
			}
			return strings.TrimRight(b.String(), "\n") + "\n"
		}))

	// ZCode (Z.ai desktop app + CLI engine): user hooks in ~/.zcode/cli/config.json,
	// {"hooks": {"enabled": true, "events": {"Event": [{"hooks": [...]}]}}}.
	add(&integration{id: "zcode", label: "ZCode", method: "hooks",
		detect: func() bool { return exists(h(".zcode", "cli")) || onPath("zcode") },
		note:   "restart ZCode; if it asks to review hooks, allow the vibetime ones"},
		zcodeHookFns(h(".zcode", "cli", "config.json")))

	// Aider: notifications-command runs every time a reply is ready (= end of a turn).
	add(&integration{id: "aider", label: "Aider", method: "hooks",
		detect: func() bool { return onPath("aider") || exists(h(".aider.conf.yml")) || exists(h(".aider")) },
		note:   "counted at the end of every reply (notifications-command in ~/.aider.conf.yml)"},
		aiderFns())

	// Command Code: Claude-format hooks in ~/.commandcode/settings.json (auto-trusted).
	add(&integration{id: "command-code", label: "Command Code", method: "hooks",
		detect: func() bool { return exists(h(".commandcode")) || onPath("command-code") },
		mcp:    &mcpTarget{path: h(".commandcode", "mcp.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".commandcode", "settings.json"), "command-code",
			[]string{"SessionStart", "PostToolUse", "Stop"}, post, plainHandler))

	// Deep Agents Code (LangChain dcode): Hooks v2 in ~/.deepagents/hooks.json.
	add(&integration{id: "deepagents", label: "Deep Agents Code", method: "hooks",
		detect: func() bool { return exists(h(".deepagents")) || onPath("dcode") || onPath("deepagents-code") },
		mcp:    &mcpTarget{path: h(".deepagents", ".mcp.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(h(".deepagents", "hooks.json"), "deepagents",
			[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd"},
			map[string]bool{"PostToolUse": true, "PostToolUseFailure": true}, plainHandler))

	// OpenHands CLI: user hooks ~/.openhands/hooks.json (used when the project has none).
	add(&integration{id: "openhands", label: "OpenHands CLI", method: "hooks",
		detect: func() bool { return exists(openhandsDir()) || onPath("openhands") },
		mcp:    &mcpTarget{path: filepath.Join(openhandsDir(), "mcp.json"), key: "mcpServers", entry: stdEntry}},
		claudeStyle(filepath.Join(openhandsDir(), "hooks.json"), "openhands",
			standardHookEvents, post, plainHandler))

	// IBM Bob (IDE): Claude-format hooks in ~/.bob/settings/settings.json (global scope).
	add(&integration{id: "bob", label: "IBM Bob", method: "hooks",
		detect: func() bool { return exists(h(".bob")) }},
		claudeStyle(h(".bob", "settings", "settings.json"), "bob",
			[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}, post, plainHandler))

	// AiderDesk: global extensions in ~/.aider-desk/extensions are hot-loaded.
	add(&integration{id: "aiderdesk", label: "AiderDesk", method: "plugin",
		detect: func() bool { return exists(h(".aider-desk")) }},
		pluginFileFns(func() string { return h(".aider-desk", "extensions") }, "vibetime.js", aiderdeskPlugin, "aiderdesk"))

	// Refact: one YAML per MCP server in ~/.config/refact/integrations.d (all OSes).
	// command is split with shell_words, so the binary path is single-quoted.
	add(&integration{id: "refact", label: "Refact.ai", method: "mcp",
		detect: func() bool { return exists(h(".config", "refact")) }},
		pluginFileFns(func() string { return h(".config", "refact", "integrations.d") }, "mcp_stdio_vibetime.yaml",
			"# vibetime __VIBETIME_VERSION__\ncommand: \"'__VIBETIME_BIN__' mcp --agent __VIBETIME_AGENT__\"\nenv: {}\navailable:\n  on_your_laptop: true\n  when_isolated: false\n", "refact"))

	// Autohand Code: {"hooks": {"enabled": true, "hooks": [{event, command, ...}]}} in ~/.autohand/config.json.
	add(&integration{id: "autohand", label: "Autohand Code", method: "hooks",
		detect: func() bool { return exists(h(".autohand")) || onPath("autohand") },
		mcp:    &mcpTarget{path: h(".autohand", "config.json"), key: "mcpServers", entry: stdEntry}},
		autohandHookFns(h(".autohand", "config.json")))

	// gptme: folder plugin in ~/.vibetime/gptme/vibetime, registered via [plugins] paths.
	add(&integration{id: "gptme", label: "gptme", method: "plugin",
		detect: func() bool { return exists(gptmeConfigDir()) || onPath("gptme") }},
		gptmeFns())

	// Neovate Code: plugins dropped into ~/.neovate/plugins are loaded automatically.
	add(&integration{id: "neovate", label: "Neovate Code", method: "plugin",
		detect: func() bool { return exists(h(".neovate")) || onPath("neovate") }},
		pluginFileFns(func() string { return h(".neovate", "plugins") }, "vibetime.js", neovatePlugin, "neovate"))

	// ------------------------------------------------ MCP-only editors and apps
	mcpOnly("zed", "Zed", func() bool { return exists(zedDir()) || onPath("zed") },
		&mcpTarget{path: filepath.Join(zedDir(), "settings.json"), key: "context_servers", entry: func(bin, agent string) *OMap {
			return obj("source", "custom", "command", bin, "args", []any{"mcp", "--agent", agent}, "env", newOMap())
		}})
	// Trae / Trae CN: Claude-format global hooks in ~/.trae/hooks.json (~/.trae-cn for the CN build),
	// {"version": 1, "hooks": {...}}. No SessionEnd event.
	for _, t := range []struct{ id, label, app, dir string }{{"trae", "Trae", "Trae", ".trae"}, {"trae-cn", "Trae CN", "Trae CN", ".trae-cn"}} {
		path := h(t.dir, "hooks.json")
		add(&integration{id: t.id, label: t.label, method: "hooks",
			detect: func() bool { return exists(vscodeUserDir(t.app)) || exists(h(t.dir)) },
			mcp:    &mcpTarget{path: filepath.Join(vscodeUserDir(t.app), "mcp.json"), key: "mcpServers", entry: stdEntry},
			note:   "restart " + t.label + "; if hooks are off, enable the global hooks in Settings > Hooks"},
			nestedHooks(path).versioned("version").grouped(t.id,
				[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}, post, plainHandler))
	}
	mcpOnly("claude-desktop", "Claude Desktop (chat)", func() bool { return exists(filepath.Dir(claudeDesktopConfig())) },
		&mcpTarget{path: claudeDesktopConfig(), key: "mcpServers", entry: stdEntry})
	if runtime.GOOS == "windows" {
		mcpOnly("visual-studio", "Visual Studio (Copilot agent)", func() bool {
			// per-instance settings dirs like 17.0_fd9e1320 (VS Code does not create them)
			m, _ := filepath.Glob(filepath.Join(os.Getenv("LOCALAPPDATA"), "Microsoft", "VisualStudio", "1*.0_*"))
			return len(m) > 0
		}, &mcpTarget{path: h(".mcp.json"), key: "servers", entry: typedEntry("stdio")})
	}
	// Continue: cn runs Claude-style hooks from ~/.continue/settings.json; the IDE extension only has MCP.
	continueMCP := &mcpTarget{path: h(".continue", "mcpServers", "vibetime.json"), key: "mcpServers", entry: stdEntry}
	add(&integration{id: "continue", label: "Continue (IDE + cn)", method: "hooks",
		detect: func() bool { return exists(h(".continue")) || onPath("cn") }, mcp: continueMCP,
		note: "cn: hooks; IDE extension: MCP"},
		withMCP("continue", claudeStyle(filepath.Join(envHome("CONTINUE_GLOBAL_DIR", ".continue"), "settings.json"), "continue",
			[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd"},
			map[string]bool{"PostToolUse": true, "PostToolUseFailure": true}, plainHandler), continueMCP))
	// Mastra Code: ~/.mastracode/hooks.json, event keys at the top level, flat handler lists (timeout in ms).
	add(&integration{id: "mastra-code", label: "Mastra Code", method: "hooks",
		detect: func() bool { return exists(h(".mastracode")) || onPath("mastracode") },
		mcp:    &mcpTarget{path: h(".mastracode", "mcp.json"), key: "mcpServers", entry: stdEntry}},
		jsonHookFile{path: func() string { return h(".mastracode", "hooks.json") }}.flat("mastra-code",
			standardHookEvents,
			func(cmd string) *OMap { return obj("type", "command", "command", cmd, "timeout", 15000) }))
	mcpOnly("amazon-q", "Amazon Q Developer (IDE)", func() bool { return exists(h(".aws", "amazonq")) },
		&mcpTarget{path: h(".aws", "amazonq", "mcp.json"), key: "mcpServers", entry: stdEntry})
	// Grok Build: Claude-compatible hook files in $GROK_HOME/hooks/*.json.
	add(&integration{id: "grok-build", label: "Grok Build", method: "hooks",
		detect: func() bool { return exists(filepath.Join(grokHome(), "config.toml")) || onPath("grok") },
		mcp:    &mcpTarget{path: filepath.Join(grokHome(), "config.toml"), toml: true}},
		jsonHookFile{path: func() string { return filepath.Join(grokHome(), "hooks", "vibetime.json") }, key: "hooks"}.grouped("grok-build",
			standardHookEvents, nil, plainHandler))

	// Kode: Claude-style hooks in ~/.kode/settings.json. Kode falls back to ~/.claude/settings.json
	// while its own file is missing, so seed it from there first (as Kode's own migration does).
	kodeSettings := func() string { return filepath.Join(envHome("KODE_CONFIG_DIR", ".kode"), "settings.json") }
	kodeHooks := jsonHookFile{path: kodeSettings, key: "hooks"}.grouped("kode",
		standardHookEvents, post, plainHandler)
	add(&integration{id: "kode", label: "Kode", method: "hooks",
		detect: func() bool { return exists(h(".kode")) || exists(h(".kode.json")) || onPath("kode") },
		mcp:    &mcpTarget{path: kodeConfig(), key: "mcpServers", entry: typedEntry("stdio")}},
		integrationFns{
			install: func(bin string) ([]string, error) {
				if !exists(kodeSettings()) {
					if b, err := os.ReadFile(filepath.Join(envHome("CLAUDE_CONFIG_DIR", ".claude"), "settings.json")); err == nil {
						if err := writeFileAtomic(kodeSettings(), b, 0o644); err != nil {
							return nil, err
						}
					}
				}
				return kodeHooks.install(bin)
			},
			uninstall: kodeHooks.uninstall,
			installed: kodeHooks.installed,
		})
	mcpOnly("blackbox", "Blackbox CLI", func() bool { return exists(h(".blackboxcli")) },
		&mcpTarget{path: h(".blackboxcli", "settings.json"), key: "mcpServers", entry: stdEntry})
	mcpOnly("pochi", "Pochi", func() bool { return exists(h(".pochi")) },
		&mcpTarget{path: h(".pochi", "config.jsonc"), key: "mcp", entry: stdEntry})
	mcpOnly("forge", "ForgeCode", func() bool { return exists(forgeDir()) || onPath("forge") && exists(h(".forge")) },
		&mcpTarget{path: filepath.Join(forgeDir(), ".mcp.json"), key: "mcpServers", entry: stdEntry})
	// Warp: file-based MCP for the app (~/.warp/.mcp.json) and the standalone Warp Agent CLI
	// (own .mcp.json next to its settings.toml). Warp has no hooks.
	mcpOnly("warp", "Warp", func() bool { return exists(h(".warp")) || exists(xdgConfig("warp-terminal")) },
		&mcpTarget{path: h(".warp", ".mcp.json"), key: "mcpServers", entry: stdEntry})
	mcpOnly("warp-cli", "Warp Agent CLI", func() bool { return exists(warpCLIDir()) },
		&mcpTarget{path: filepath.Join(warpCLIDir(), ".mcp.json"), key: "mcpServers", entry: stdEntry})
	// Codebuff / Freebuff: ~/.agents/mcp.json (strict stdio schema: type, command, args, env; ~/.agents
	// needs no trust). No hooks or plugins: .agents/*.ts are custom agents, not lifecycle hooks.
	mcpOnly("codebuff", "Codebuff / Freebuff", func() bool {
		return exists(h(".config", "manicode")) || exists(h(".config", "freebuff")) || onPath("codebuff", "freebuff")
	},
		&mcpTarget{path: h(".agents", "mcp.json"), key: "mcpServers", entry: typedEntry("stdio")})
	// Meta Muse Code: Claude-format hooks in ~/.config/muse/settings.json (needs "schema_version": 1;
	// a malformed file breaks every muse command). Hooks get a cleared env (HOME, PATH, MUSE_SESSION_ID).
	// PostLLMCall carries usage + model. Old MCP entries (0.2.17) are migrated away.
	museCfg := h(".config", "muse", "settings.json")
	museEvents := []string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "PostLLMCall",
		"Stop", "StopFailure", "SessionEnd"}
	add(&integration{id: "muse-code", label: "Muse Code (Meta)", method: "hooks",
		detect: func() bool { return exists(filepath.Dir(museCfg)) || onPath("muse") },
		mcp:    &mcpTarget{path: museCfg, key: "mcp_servers", entry: stdEntry},
		note:   "start a new muse session to load the hooks"},
		nestedHooks(museCfg).versioned("schema_version").grouped("muse-code", museEvents,
			map[string]bool{"PostToolUse": true, "PostToolUseFailure": true}, plainHandler))
	// Poolside (pool): Claude-style payloads, hooks in ~/.config/poolside/settings.yaml.
	poolCfg := h(".config", "poolside", "settings.yaml")
	add(&integration{id: "pool", label: "Poolside (pool)", method: "hooks",
		detect: func() bool { return exists(filepath.Dir(poolCfg)) || onPath("pool") },
		note:   "restart pool to load the hooks"},
		textConfig{
			path: func() string { return poolCfg },
			set:  poolSetHooks, remove: poolRemoveHooks,
			present: func(text string) bool { return strings.Contains(text, poolMark) },
		}.handlers())
	// Rovo Dev CLI: eventHooks.events in ~/.rovodev/config.yml (only the first item per event runs).
	rovoCfg := h(".rovodev", "config.yml")
	add(&integration{id: "rovodev", label: "Rovo Dev CLI", method: "hooks",
		detect: func() bool { return exists(h(".rovodev")) },
		mcp:    &mcpTarget{path: h(".rovodev", "mcp.json"), key: "mcpServers", entry: stdEntry},
		note:   "restart Rovo Dev to load the hooks"},
		textConfig{
			path: func() string { return rovoCfg },
			set:  rovoSetHooks, remove: rovoRemoveHooks,
			present: func(text string) bool { return strings.Contains(text, " hook rovodev --event ") },
		}.handlers())
	// GitHub Copilot for JetBrains / Xcode: global mcp.json of the Copilot language server.
	mcpOnly("copilot-jetbrains", "GitHub Copilot (JetBrains)", func() bool { return exists(copilotDir("intellij")) },
		&mcpTarget{path: filepath.Join(copilotDir("intellij"), "mcp.json"), key: "servers", entry: stdEntry})
	mcpOnly("copilot-xcode", "GitHub Copilot (Xcode)", func() bool { return exists(copilotDir("xcode")) },
		&mcpTarget{path: filepath.Join(copilotDir("xcode"), "mcp.json"), key: "servers", entry: stdEntry})
	mcpOnly("jetbrains-ai", "JetBrains AI Assistant", func() bool {
		return exists(h(".ai")) || exists(filepath.Join(os.Getenv("APPDATA"), "JetBrains")) ||
			exists(h(".config", "JetBrains")) || exists(h("Library", "Application Support", "JetBrains"))
	}, &mcpTarget{path: h(".ai", "mcp", "mcp.json"), key: "mcpServers", entry: stdEntry})

	// YAML configs: Goose extensions, Hermes Agent mcp_servers.
	gooseCfg := gooseConfig()
	// Goose: lifecycle hooks via an Open Plugins dir (~/.agents/plugins, newer releases) plus
	// the MCP extension so older releases keep tracking file activity.
	gooseMCP := yamlEntryFns(gooseCfg, "extensions", func(bin string) []string {
		return []string{"name: vibetime", "type: stdio", "cmd: " + yamlQuote(bin),
			"args: [mcp, --agent, goose]", "enabled: true", "timeout: 300"}
	})
	gooseHooks := openPluginFns(func() string { return h(".agents", "plugins", "vibetime") }, "goose",
		[]string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd"})
	add(&integration{id: "goose", label: "Goose", method: "hooks",
		detect: func() bool { return exists(filepath.Dir(gooseCfg)) || onPath("goose") },
		note:   "hooks need goose with plugin support; MCP extension kept as fallback"},
		integrationFns{
			install: func(bin string) ([]string, error) {
				p1, err := gooseHooks.install(bin)
				if err != nil {
					return p1, err
				}
				p2, err := gooseMCP.install(bin)
				return append(p1, p2...), err
			},
			uninstall: func() ([]string, error) {
				p1, err := gooseHooks.uninstall()
				p2, e := gooseMCP.uninstall()
				if e != nil {
					err = e
				}
				return append(p1, p2...), err
			},
			installed: func() bool { return gooseHooks.installed() || gooseMCP.installed() },
		})
	hermesCfg := filepath.Join(hermesHome(), "config.yaml")
	// Hermes Agent: a Python plugin in ~/.hermes/plugins (opt-in via plugins.enabled).
	hermesMCP := yamlEntryFns(hermesCfg, "mcp_servers", func(bin string) []string { return nil })
	hermesDir := func() string { return filepath.Join(hermesHome(), "plugins", "vibetime") }
	hermesPlugin := pluginFileFns(hermesDir, "__init__.py", hermesPlugin, "hermes")
	add(&integration{id: "hermes", label: "Hermes Agent", method: "plugin",
		detect: func() bool { return exists(hermesHome()) || onPath("hermes") }},
		integrationFns{
			install: func(bin string) ([]string, error) {
				manifest := filepath.Join(hermesDir(), "plugin.yaml")
				if err := writeGeneratedFile(manifest, []byte("name: vibetime\nversion: \""+Version+"\"\ndescription: VibeTime activity tracking\n")); err != nil {
					return nil, err
				}
				touched, err := hermesPlugin.install(bin)
				if err != nil {
					return touched, err
				}
				hermesMCP.uninstall() // older setups registered the MCP server
				b, _ := os.ReadFile(hermesCfg)
				if t := yamlEnableListItem(string(b), "plugins", "enabled", "vibetime"); t != string(b) {
					backup(hermesCfg, b)
					err = writeFileAtomic(hermesCfg, []byte(t), 0o644)
				}
				return append([]string{manifest, hermesCfg}, touched...), err
			},
			uninstall: func() ([]string, error) {
				hermesMCP.uninstall()
				if !exists(hermesDir()) {
					return nil, nil
				}
				return []string{hermesDir()}, os.RemoveAll(hermesDir())
			},
			installed: hermesPlugin.installed,
		})
}

func kodeConfig() string {
	if d := os.Getenv("KODE_CONFIG_DIR"); d != "" {
		return filepath.Join(d, ".kode.json")
	}
	return h(".kode.json")
}

// forgeDir: $FORGE_CONFIG, legacy ~/forge when it exists, else ~/.forge.
func forgeDir() string {
	if d := os.Getenv("FORGE_CONFIG"); d != "" {
		return d
	}
	if exists(h("forge", ".forge.db")) || exists(h("forge", ".mcp.json")) {
		return h("forge")
	}
	return h(".forge")
}

func openhandsDir() string { return envHome("OPENHANDS_PERSISTENCE_DIR", ".openhands") }

func devinConfig() string {
	if runtime.GOOS == "windows" {
		if ad := os.Getenv("APPDATA"); ad != "" {
			return filepath.Join(ad, "devin", "config.json")
		}
	}
	return xdgConfig("devin", "config.json")
}

func kimiHome() string {
	if d := os.Getenv("KIMI_CODE_HOME"); d != "" {
		return d
	}
	if exists(h(".kimi-code")) || !exists(h(".kimi")) {
		return h(".kimi-code")
	}
	return h(".kimi")
}

func grokHome() string { return envHome("GROK_HOME", ".grok") }

func zedDir() string {
	if runtime.GOOS == "windows" {
		if ad := os.Getenv("APPDATA"); ad != "" {
			return filepath.Join(ad, "Zed")
		}
	}
	return xdgConfig("zed")
}

func claudeDesktopConfig() string {
	switch runtime.GOOS {
	case "darwin":
		return h("Library", "Application Support", "Claude", "claude_desktop_config.json")
	case "windows":
		if ad := os.Getenv("APPDATA"); ad != "" {
			return filepath.Join(ad, "Claude", "claude_desktop_config.json")
		}
	}
	return xdgConfig("Claude", "claude_desktop_config.json")
}

func gooseConfig() string {
	if runtime.GOOS == "windows" {
		if ad := os.Getenv("APPDATA"); ad != "" {
			return filepath.Join(ad, "Block", "goose", "config", "config.yaml")
		}
	}
	return xdgConfig("goose", "config.yaml")
}

func hermesHome() string {
	if d := strings.TrimSpace(os.Getenv("HERMES_HOME")); d != "" {
		return d
	}
	if runtime.GOOS == "windows" {
		if la := os.Getenv("LOCALAPPDATA"); la != "" {
			return filepath.Join(la, "hermes")
		}
	}
	return h(".hermes")
}

// YAML and TOML integrations share the file lifecycle, not their parsers.
// Some agents want an empty config retained; others use a dedicated hooks file.
type textConfig struct {
	path        func() string
	set         func(text, bin string) (string, error)
	remove      func(text string) string
	present     func(text string) bool
	removeEmpty bool
}

func (c textConfig) handlers() integrationFns {
	install := func(bin string) ([]string, error) {
		path := c.path()
		b, err := os.ReadFile(path)
		if err != nil && !os.IsNotExist(err) {
			return nil, err
		}
		out, err := c.set(string(b), bin)
		if err != nil {
			return []string{path}, err
		}
		return []string{path}, updateText(path, b, out)
	}
	uninstall := func() ([]string, error) {
		path := c.path()
		b, err := os.ReadFile(path)
		if os.IsNotExist(err) {
			return nil, nil
		}
		if err != nil {
			return nil, err
		}
		out := c.remove(string(b))
		if out == string(b) {
			return nil, nil
		}
		backup(path, b)
		if c.removeEmpty && strings.TrimSpace(out) == "" {
			return []string{path}, os.Remove(path)
		}
		return []string{path}, writeFileAtomic(path, []byte(out), 0o644)
	}
	installed := func() bool {
		b, err := os.ReadFile(c.path())
		return err == nil && c.present(string(b))
	}
	return integrationFns{install, uninstall, installed}
}

func updateText(path string, original []byte, out string) error {
	if out == string(original) {
		return nil
	}
	backup(path, original)
	return writeFileAtomic(path, []byte(out), 0o644)
}

// tomlHookFns appends our [[hooks]] tables to a TOML file (and drops them again).
func tomlHookFns(path func() string, removeEmpty bool, blocks func(bin string) string) integrationFns {
	return textConfig{
		path: path, remove: removeVibeHooks, present: isOurs, removeEmpty: removeEmpty,
		set: func(text, bin string) (string, error) {
			text = strings.TrimRight(removeVibeHooks(text), "\n")
			if text != "" {
				text += "\n\n"
			}
			return text + blocks(bin), nil
		},
	}.handlers()
}

// ---------------------------------------------------------------- ZCode

func zcodeHookFns(path string) integrationFns {
	install := func(bin string) ([]string, error) {
		return []string{path}, editJSON(path, func(root *OMap) bool {
			hooks := root.Obj("hooks")
			hooks.Set("enabled", true)
			events := hooks.Obj("events")
			removeClaudeStyle(events)
			for _, ev := range []string{"SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop"} {
				h := obj("type", "command", "command", hookCmd(bin, "zcode", ev), "timeoutMs", 15000)
				events.Set(ev, append(events.Arr(ev), obj("hooks", []any{h})))
			}
			return true
		})
	}
	uninstall := func() ([]string, error) {
		if !exists(path) {
			return nil, nil
		}
		return []string{path}, editJSON(path, func(root *OMap) bool {
			hv, _ := root.Get("hooks")
			hooks, _ := hv.(*OMap)
			if hooks == nil {
				return false
			}
			ev, _ := hooks.Get("events")
			events, _ := ev.(*OMap)
			if events == nil || !removeClaudeStyle(events) {
				return false
			}
			if events.Len() == 0 {
				root.Delete("hooks")
			}
			return true
		})
	}
	return integrationFns{install, uninstall, func() bool { return fileHasOurHook(path) }}
}

// ---------------------------------------------------------------- Autohand

// autohand event -> the Claude-style name `vibetime hook` understands
var autohandEvents = [][2]string{{"session-start", "SessionStart"}, {"pre-prompt", "UserPromptSubmit"},
	{"post-tool", "PostToolUse"}, {"stop", "Stop"}, {"session-end", "SessionEnd"}}

func autohandHookFns(path string) integrationFns {
	drop := func(hooks *OMap) bool {
		changed := false
		var keep []any
		for _, x := range hooks.Arr("hooks") {
			if o, ok := x.(*OMap); ok && isOurs(o.Str("command")) {
				changed = true
				continue
			}
			keep = append(keep, x)
		}
		if changed {
			hooks.Set("hooks", append([]any{}, keep...))
		}
		return changed
	}
	install := func(bin string) ([]string, error) {
		return []string{path}, editJSON(path, func(root *OMap) bool {
			hooks := root.Obj("hooks")
			if _, ok := hooks.Get("enabled"); !ok {
				hooks.Set("enabled", true)
			}
			drop(hooks)
			list := hooks.Arr("hooks")
			for _, e := range autohandEvents {
				list = append(list, obj("event", e[0], "command", hookCmd(bin, "autohand", e[1]),
					"description", "vibetime: count coding time", "enabled", true, "timeout", 15000))
			}
			hooks.Set("hooks", list)
			return true
		})
	}
	uninstall := func() ([]string, error) {
		if !exists(path) {
			return nil, nil
		}
		return []string{path}, editJSON(path, func(root *OMap) bool {
			hv, _ := root.Get("hooks")
			hooks, _ := hv.(*OMap)
			return hooks != nil && drop(hooks)
		})
	}
	return integrationFns{install, uninstall, func() bool { return fileHasOurHook(path) }}
}

// ---------------------------------------------------------------- gptme

// gptmeConfigDir mirrors platformdirs.user_config_dir("gptme").
func gptmeConfigDir() string {
	switch runtime.GOOS {
	case "windows":
		if d := os.Getenv("LOCALAPPDATA"); d != "" {
			return filepath.Join(d, "gptme", "gptme")
		}
	case "darwin":
		return h("Library", "Application Support", "gptme")
	}
	return xdgConfig("gptme")
}

func gptmePluginsDir() string { return h(".vibetime", "gptme") }

var (
	tomlTableRe = regexp.MustCompile(`^\s*\[`)
	tomlArrayRe = func(key string) *regexp.Regexp {
		return regexp.MustCompile(`^(\s*` + key + `\s*=\s*\[)(.*)(\]\s*(#.*)?)$`)
	}
)

// gptmeEditPlugins adds (add=true) or removes our entries in the [plugins] table:
// dir in `paths`, and "vibetime" in a non-empty `enabled` allowlist.
func gptmeEditPlugins(text, dir string, add bool) (string, error) {
	q := tomlString(dir)
	lines := strings.Split(text, "\n")
	start := -1
	for i, l := range lines {
		if strings.TrimSpace(l) == "[plugins]" {
			start = i
			break
		}
	}
	if start < 0 {
		if !add {
			return text, nil
		}
		t := strings.TrimRight(text, "\n")
		if t != "" {
			t += "\n\n"
		}
		return t + "[plugins]\npaths = [" + q + "]\n", nil
	}
	end := len(lines)
	for i := start + 1; i < len(lines); i++ {
		if tomlTableRe.MatchString(lines[i]) {
			end = i
			break
		}
	}
	// edit one single-line array; elems is the text between the brackets
	edit := func(key, item string, onlyNonEmpty bool) (bool, error) {
		re := tomlArrayRe(key)
		for i := start + 1; i < end; i++ {
			if !strings.HasPrefix(strings.TrimSpace(lines[i]), key) {
				continue
			}
			m := re.FindStringSubmatch(lines[i])
			if m == nil {
				if strings.Contains(lines[i], "=") && strings.HasPrefix(strings.Fields(strings.ReplaceAll(lines[i], "=", " = "))[0], key) {
					return true, fmt.Errorf("multi-line plugins.%s is not supported: add %s to it by hand", key, item)
				}
				continue
			}
			var elems []string
			for _, e := range strings.Split(m[2], ",") {
				if e = strings.TrimSpace(e); e != "" && e != item {
					elems = append(elems, e)
				}
			}
			if add && (!onlyNonEmpty || len(elems) > 0) {
				elems = append(elems, item)
			}
			lines[i] = m[1] + strings.Join(elems, ", ") + m[3]
			return true, nil
		}
		return false, nil
	}
	found, err := edit("paths", q, false)
	if err != nil {
		return text, err
	}
	if !found && add {
		lines = append(lines[:start+1], append([]string{"paths = [" + q + "]"}, lines[start+1:]...)...)
		end++
	}
	if _, err := edit("enabled", `"vibetime"`, true); err != nil {
		return text, err
	}
	out := strings.Join(lines, "\n")
	if !add { // drop a [plugins] table we left empty
		out = strings.Replace(out, "[plugins]\npaths = []\n", "", 1)
		out = strings.TrimRight(out, "\n") + "\n"
		if strings.TrimSpace(out) == "" {
			out = ""
		}
	}
	return out, nil
}

func gptmeFns() integrationFns {
	cfg := func() string { return filepath.Join(gptmeConfigDir(), "config.toml") }
	pdir := filepath.Join(gptmePluginsDir(), "vibetime")
	install := func(bin string) ([]string, error) {
		src := strings.NewReplacer("__VIBETIME_BIN__", jsString(bin), "__VIBETIME_AGENT__", "gptme").Replace(gptmeHooks)
		if err := writeGeneratedFile(filepath.Join(pdir, "__init__.py"), []byte("# vibetime plugin for gptme\n")); err != nil {
			return nil, err
		}
		if err := writeGeneratedFile(filepath.Join(pdir, "hooks", "vibetime_hooks.py"), []byte(src)); err != nil {
			return nil, err
		}
		p := cfg()
		b, _ := os.ReadFile(p)
		t, err := gptmeEditPlugins(string(b), gptmePluginsDir(), true)
		if err != nil {
			return []string{pdir}, err
		}
		if t != string(b) {
			backup(p, b)
			if err := writeFileAtomic(p, []byte(t), 0o644); err != nil {
				return nil, err
			}
		}
		return []string{p, pdir}, nil
	}
	uninstall := func() ([]string, error) {
		var touched []string
		if exists(pdir) {
			touched = append(touched, pdir)
			if err := os.RemoveAll(pdir); err != nil {
				return touched, err
			}
			_ = os.Remove(gptmePluginsDir())
		}
		p := cfg()
		if b, err := os.ReadFile(p); err == nil {
			if t, err := gptmeEditPlugins(string(b), gptmePluginsDir(), false); err == nil && t != string(b) {
				backup(p, b)
				touched = append(touched, p)
				if err := writeFileAtomic(p, []byte(t), 0o644); err != nil {
					return touched, err
				}
			}
		}
		return touched, nil
	}
	installed := func() bool { return exists(filepath.Join(pdir, "hooks", "vibetime_hooks.py")) }
	return integrationFns{install, uninstall, installed}
}

// ---------------------------------------------------------------- Aider

var aiderOurLine = regexp.MustCompile(`(?m)^notifications(-command)?:.*# vibetime\r?\n?`)
var aiderUserCmd = regexp.MustCompile(`(?m)^notifications-command:`)

var aiderNotifications = regexp.MustCompile(`(?m)^notifications:.*\r?\n?`)

func aiderFns() integrationFns {
	path := h(".aider.conf.yml")
	return textConfig{
		path:    func() string { return path },
		present: isOurs, removeEmpty: true,
		remove: func(text string) string { return aiderOurLine.ReplaceAllString(text, "") },
		set: func(text, bin string) (string, error) {
			text = aiderOurLine.ReplaceAllString(text, "")
			if aiderUserCmd.MatchString(text) {
				return "", fmt.Errorf("%s already has a notifications-command", path)
			}
			text = aiderNotifications.ReplaceAllString(text, "")
			if text != "" && !strings.HasSuffix(text, "\n") {
				text += "\n"
			}
			return text + "notifications: true  # vibetime\nnotifications-command: " +
				yamlQuote(hookCmd(bin, "aider", "Stop")) + "  # vibetime\n", nil
		},
	}.handlers()
}

// ---------------------------------------------------------------- YAML maps

func yamlQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }

func indentOf(l string) int { return len(l) - len(strings.TrimLeft(l, " ")) }

// yamlTopKey finds a top-level "key:" line; inline reports "key: {}" (empty flow map).
func yamlTopKey(lines []string, key string) (idx int, inline bool) {
	re := regexp.MustCompile(`^` + regexp.QuoteMeta(key) + `:\s*(\{\s*\})?\s*(#.*)?$`)
	for i, l := range lines {
		if m := re.FindStringSubmatch(strings.TrimRight(l, "\r")); m != nil {
			return i, m[1] != ""
		}
	}
	return -1, false
}

// yamlBlockEnd returns the index after the block of lines nested under lines[i].
func yamlBlockEnd(lines []string, i int) int {
	ind := indentOf(lines[i])
	j := i + 1
	last := i
	for ; j < len(lines); j++ {
		t := strings.TrimSpace(lines[j])
		if t == "" || strings.HasPrefix(t, "#") {
			continue
		}
		if indentOf(lines[j]) <= ind {
			break
		}
		last = j
	}
	return last + 1
}

// yamlRemoveEntry drops "  name:" (and everything nested under it) from the top-level map key.
func yamlRemoveEntry(text, key, name string) string {
	lines := strings.Split(text, "\n")
	top, _ := yamlTopKey(lines, key)
	if top < 0 {
		return text
	}
	end := yamlBlockEnd(lines, top)
	re := regexp.MustCompile(`^\s+` + regexp.QuoteMeta(name) + `:\s*(#.*)?$`)
	for i := top + 1; i < end; i++ {
		if re.MatchString(strings.TrimRight(lines[i], "\r")) {
			j := yamlBlockEnd(lines, i)
			lines = append(lines[:i], lines[j:]...)
			break
		}
	}
	// an emptied map becomes {} so the key keeps its type
	if e := yamlBlockEnd(lines, top); e == top+1 {
		lines[top] = key + ": {}"
	}
	return strings.Join(lines, "\n")
}

// yamlSetEntry writes name: {body...} into the top-level map key (block style).
func yamlSetEntry(text, key, name string, body []string) string {
	text = yamlRemoveEntry(text, key, name)
	lines := strings.Split(text, "\n")
	if text == "" {
		lines = nil
	}
	top, inline := yamlTopKey(lines, key)
	ind := 2
	if top >= 0 && !inline {
		for j := top + 1; j < len(lines); j++ {
			t := strings.TrimSpace(lines[j])
			if t == "" || strings.HasPrefix(t, "#") {
				continue
			}
			if n := indentOf(lines[j]); n > 0 {
				ind = n
			}
			break
		}
	}
	pad := strings.Repeat(" ", ind)
	block := []string{pad + name + ":"}
	for _, b := range body {
		block = append(block, pad+pad+b)
	}
	if top < 0 {
		for len(lines) > 0 && strings.TrimSpace(lines[len(lines)-1]) == "" {
			lines = lines[:len(lines)-1]
		}
		lines = append(append(lines, key+":"), block...)
		return strings.Join(lines, "\n") + "\n"
	}
	lines[top] = key + ":"
	out := append([]string{}, lines[:top+1]...)
	out = append(out, block...)
	out = append(out, lines[top+1:]...)
	return strings.Join(out, "\n")
}

var yamlVibeEntry = regexp.MustCompile(`(?m)^\s+vibetime:`)

func yamlEntryFns(path, key string, body func(bin string) []string) integrationFns {
	return textConfig{
		path: func() string { return path },
		set: func(text, bin string) (string, error) {
			return yamlSetEntry(text, key, "vibetime", body(bin)), nil
		},
		remove:  func(text string) string { return yamlRemoveEntry(text, key, "vibetime") },
		present: func(text string) bool { return yamlVibeEntry.MatchString(text) && strings.Contains(text, "--agent") },
	}.handlers()
}

// copilotDir: ~/.config/github-copilot/<ide> (Windows: %LOCALAPPDATA%\github-copilot\<ide>).
func copilotDir(ide string) string {
	if runtime.GOOS == "windows" {
		if la := os.Getenv("LOCALAPPDATA"); la != "" {
			return filepath.Join(la, "github-copilot", ide)
		}
	}
	return h(".config", "github-copilot", ide)
}

func envHome(env string, def ...string) string {
	if d := os.Getenv(env); d != "" {
		return d
	}
	return h(def...)
}

func interpreterHome() string { return envHome("INTERPRETER_HOME", ".openinterpreter") }
func openharnessHome() string { return envHome("OPENHARNESS_CONFIG_DIR", ".openharness") }
func jcodeHome() string       { return envHome("JCODE_HOME", ".jcode") }
func clawHome() string        { return envHome("CLAW_CONFIG_HOME", ".claw") }
func codewhaleHome() string   { return envHome("CODEWHALE_HOME", ".codewhale") }
func everyCodeHome() string   { return envHome("CODE_HOME", ".code") }

func claurstHome() string {
	if d := os.Getenv("CLAURST_HOME"); d != "" {
		return d
	}
	if exists(h(".claurst")) {
		return h(".claurst")
	}
	return xdgConfig("claurst")
}

func openclawState() string { return envHome("OPENCLAW_STATE_DIR", ".openclaw") }

func openclawConfig() string {
	if p := os.Getenv("OPENCLAW_CONFIG_PATH"); p != "" {
		return p
	}
	return filepath.Join(openclawState(), "openclaw.json")
}

// openclawFns writes ~/.openclaw/vibetime-plugin/{package.json,openclaw.plugin.json,index.js}
// and registers it in openclaw.json.
func openclawFns() integrationFns {
	dir := func() string { return filepath.Join(openclawState(), "vibetime-plugin") }
	code := pluginFileFns(dir, "index.js", openclawPlugin, "openclaw")
	files := map[string]string{
		"package.json": `{
  "name": "vibetime-openclaw",
  "version": "1.0.0",
  "private": true,
  "type": "module",
  "openclaw": { "extensions": ["./index.js"] }
}
`,
		"openclaw.plugin.json": `{
  "id": "vibetime",
  "name": "vibetime",
  "description": "Reports agent runs and tool calls to vibetime.",
  "activation": { "onStartup": true },
  "configSchema": { "type": "object", "additionalProperties": true }
}
`,
	}
	install := func(bin string) ([]string, error) {
		paths, err := code.install(bin)
		if err != nil {
			return paths, err
		}
		for name, body := range files {
			p := filepath.Join(dir(), name)
			if err := writeGeneratedFile(p, []byte(body)); err != nil {
				return paths, err
			}
			paths = append(paths, p)
		}
		err = editJSON(openclawConfig(), func(root *OMap) bool {
			plugins := root.Obj("plugins")
			load := plugins.Obj("load")
			lp := load.Arr("paths")
			have := false
			for _, v := range lp {
				if s, _ := v.(string); s == dir() {
					have = true
				}
			}
			if !have {
				load.Set("paths", append(lp, dir()))
			}
			if allow := plugins.Arr("allow"); len(allow) > 0 {
				found := false
				for _, v := range allow {
					found = found || v == "vibetime"
				}
				if !found {
					plugins.Set("allow", append(allow, "vibetime"))
				}
			}
			entry := plugins.Obj("entries").Obj("vibetime")
			entry.Set("enabled", true)
			entry.Obj("hooks").Set("allowConversationAccess", true)
			return true
		})
		return append(paths, openclawConfig()), err
	}
	uninstall := func() ([]string, error) {
		var paths []string
		if exists(dir()) {
			if err := os.RemoveAll(dir()); err != nil {
				return nil, err
			}
			paths = append(paths, dir())
		}
		if !exists(openclawConfig()) {
			return paths, nil
		}
		err := editJSON(openclawConfig(), func(root *OMap) bool {
			v, ok := root.Get("plugins")
			plugins, _ := v.(*OMap)
			if !ok || plugins == nil {
				return false
			}
			drop := func(arr []any, x string) []any {
				out := []any{}
				for _, v := range arr {
					if s, _ := v.(string); s != x {
						out = append(out, v)
					}
				}
				return out
			}
			if lv, ok := plugins.Get("load"); ok {
				if load, _ := lv.(*OMap); load != nil && load.Arr("paths") != nil {
					load.Set("paths", drop(load.Arr("paths"), dir()))
				}
			}
			if plugins.Arr("allow") != nil {
				plugins.Set("allow", drop(plugins.Arr("allow"), "vibetime"))
			}
			if ev, ok := plugins.Get("entries"); ok {
				if entries, _ := ev.(*OMap); entries != nil {
					entries.Delete("vibetime")
				}
			}
			return true
		})
		return append(paths, openclawConfig()), err
	}
	installed := func() bool {
		b, _ := os.ReadFile(openclawConfig())
		return code.installed() && strings.Contains(string(b), "vibetime-plugin")
	}
	return integrationFns{install, uninstall, installed}
}

var codewhaleEvents = [][2]string{{"session_start", "SessionStart"}, {"message_submit", "UserPromptSubmit"},
	{"tool_call_after", "PostToolUse"}, {"turn_end", "Stop"}, {"session_end", "SessionEnd"}}

// codewhaleFns appends a managed block of background [[hooks.hooks]] entries to config.toml.
func codewhaleFns(path string) integrationFns {
	install := func(bin string) ([]string, error) {
		rest, orig, err := dshStrip(path)
		if err != nil {
			return nil, err
		}
		var b strings.Builder
		b.WriteString(dshBegin + "\n")
		for i, e := range codewhaleEvents {
			if i > 0 {
				b.WriteString("\n")
			}
			fmt.Fprintf(&b, "[[hooks.hooks]]\nname = \"vibetime\"\nevent = %q\ncommand = %q\nbackground = true\ntimeout_secs = 15\n",
				e[0], hookCmd(bin, "codewhale", e[1]))
		}
		b.WriteString(dshEnd + "\n")
		if rest = strings.TrimRight(rest, "\n"); rest != "" {
			rest += "\n\n"
		}
		return []string{path}, updateText(path, orig, rest+b.String())
	}
	f := jcodeFns(path) // same managed-block removal and detection
	return integrationFns{install, f.uninstall, f.installed}
}

func reasonixHome() string {
	if d := os.Getenv("REASONIX_HOME"); d != "" {
		return d
	}
	if runtime.GOOS == "windows" {
		if d, err := os.UserConfigDir(); err == nil {
			return filepath.Join(d, "reasonix")
		}
	}
	return h(".reasonix")
}

// snakeEvents maps OpenHarness/jcode hook keys to the Claude event names passed via --event.
var snakeEvents = [][2]string{{"session_start", "SessionStart"}, {"user_prompt_submit", "UserPromptSubmit"},
	{"post_tool_use", "PostToolUse"}, {"stop", "Stop"}, {"session_end", "SessionEnd"}}

// snakeHooksFns: OpenHarness {"hooks": {"session_start": [{"type": "command", "command": ...}]}}.
func snakeHooksFns(path, agent string) integrationFns {
	return nestedHooks(path).handlers(func(hooks *OMap, bin string) {
		for _, e := range snakeEvents {
			hooks.Set(e[0], append(hooks.Arr(e[0]), obj("type", "command", "command", hookCmd(bin, agent, e[1]), "timeout_seconds", 15)))
		}
	})
}

var jcodeEvents = [][2]string{{"session_start", "SessionStart"}, {"turn_start", "UserPromptSubmit"},
	{"post_tool", "PostToolUse"}, {"turn_end", "Stop"}, {"session_end", "SessionEnd"}}

var tomlHooksHeader = regexp.MustCompile(`(?m)^[ \t]*\[hooks\][ \t]*(#.*)?$`)

// jcodeFns keeps a managed block of hook keys inside the [hooks] table of jcode's config.toml
// (adding the table when missing); keys the user already set are left alone.
func jcodeFns(path string) integrationFns {
	install := func(bin string) ([]string, error) {
		rest, orig, err := dshStrip(path)
		if err != nil {
			return nil, err
		}
		var keys strings.Builder
		loc := tomlHooksHeader.FindStringIndex(rest)
		table := ""
		if loc != nil {
			table = rest[loc[1]:]
			if m := tomlHeader.FindStringIndex(strings.TrimPrefix(table, "\n")); m != nil {
				table = strings.TrimPrefix(table, "\n")[:m[0]]
			}
		}
		for _, e := range jcodeEvents {
			if regexp.MustCompile(`(?m)^[ \t]*` + e[0] + `[ \t]*=`).MatchString(table) {
				continue
			}
			fmt.Fprintf(&keys, "%s = %q\n", e[0], hookCmd(bin, "jcode", e[1]))
		}
		var out string
		if loc != nil {
			end := loc[1]
			if end < len(rest) && rest[end] == '\n' {
				end++
			}
			prefix := rest[:end]
			if !strings.HasSuffix(prefix, "\n") {
				prefix += "\n"
			}
			out = prefix + dshBegin + "\n" + keys.String() + dshEnd + "\n" + rest[end:]
		} else {
			if rest = strings.TrimRight(rest, "\n"); rest != "" {
				rest += "\n\n"
			}
			out = rest + dshBegin + "\n[hooks]\n" + keys.String() + dshEnd + "\n"
		}
		return []string{path}, updateText(path, orig, out)
	}
	uninstall := func() ([]string, error) {
		if !exists(path) {
			return nil, nil
		}
		rest, _, err := dshStrip(path)
		if err != nil {
			return nil, err
		}
		return []string{path}, writeFileAtomic(path, []byte(rest), 0o644)
	}
	installed := func() bool {
		b, _ := os.ReadFile(path)
		return strings.Contains(string(b), dshBegin)
	}
	return integrationFns{install, uninstall, installed}
}

func dshHome() string { return envHome("DSH_HOME", ".dsh") }

const dshBegin, dshEnd = "# >>> vibetime (managed by `vibetime setup`)", "# <<< vibetime"

// dshFns wraps the plugin file writer with the cordis.patch.yml row that mounts it.
func dshFns(hooks integrationFns) integrationFns {
	patch := func() string { return filepath.Join(dshHome(), "cordis.patch.yml") }
	install := func(bin string) ([]string, error) {
		paths, err := hooks.install(bin)
		if err != nil {
			return paths, err
		}
		// relative plugin paths resolve beside the patch file
		block := dshBegin + "\n- insert:\n    - id: vibetime\n      name: './vibetime-dsh.mjs'\n" + dshEnd + "\n"
		path := patch()
		rest, orig, err := dshStrip(path)
		if err != nil {
			return paths, err
		}
		if t := strings.TrimSpace(rest); t == "[]" || t == "" {
			rest = ""
		} else if strings.HasPrefix(t, "[") {
			return paths, fmt.Errorf("%s: flow-style YAML list, add the vibetime-hooks row by hand", patch())
		} else if !strings.HasSuffix(rest, "\n") {
			rest += "\n"
		}
		return append(paths, path), updateText(path, orig, rest+block)
	}
	uninstall := func() ([]string, error) {
		paths, err := hooks.uninstall()
		if !exists(patch()) {
			return paths, err
		}
		rest, _, e := dshStrip(patch())
		if e == nil {
			if strings.TrimSpace(rest) == "" {
				e = os.Remove(patch())
			} else {
				e = writeFileAtomic(patch(), []byte(rest), 0o644)
			}
		}
		if err == nil {
			err = e
		}
		return append(paths, patch()), err
	}
	installed := func() bool {
		b, _ := os.ReadFile(patch())
		return hooks.installed() && strings.Contains(string(b), dshBegin)
	}
	return integrationFns{install, uninstall, installed}
}

// dshStrip returns the file minus our managed block, plus its original bytes for backup.
func dshStrip(path string) (string, []byte, error) {
	b, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return "", nil, nil
	}
	if err != nil {
		return "", nil, err
	}
	s := string(b)
	before, tail, found := strings.Cut(s, dshBegin)
	if !found {
		return s, b, nil
	}
	_, after, found := strings.Cut(tail, dshEnd)
	if !found {
		return "", nil, fmt.Errorf("%s: unterminated vibetime block", path)
	}
	return before + strings.TrimPrefix(after, "\n"), b, nil
}

// ---------------------------------------------------------------- Cline hook scripts

var clineHookNames = []string{"TaskStart", "TaskResume", "UserPromptSubmit", "PostToolUse", "TaskComplete", "TaskCancel"}

// documentsDir mirrors how Cline resolves the user's Documents folder.
func documentsDir() string {
	if runtime.GOOS == "windows" {
		if out, err := exec.Command("powershell", "-NoProfile", "-NonInteractive", "-Command",
			"[Environment]::GetFolderPath('MyDocuments')").Output(); err == nil {
			if d := strings.TrimSpace(string(out)); d != "" {
				return d
			}
		}
		return h("Documents")
	}
	if runtime.GOOS == "linux" {
		if b, err := os.ReadFile(xdgConfig("user-dirs.dirs")); err == nil {
			if m := regexp.MustCompile(`(?m)^XDG_DOCUMENTS_DIR="?([^"\n]+)"?`).FindSubmatch(b); m != nil {
				d := strings.ReplaceAll(string(m[1]), "$HOME", homeDir())
				if filepath.Clean(d) != filepath.Clean(homeDir()) {
					return d
				}
			}
		}
	}
	return h("Documents")
}

func clineHookFns(dir func() string) integrationFns {
	file := func(name string) string {
		if runtime.GOOS == "windows" {
			name += ".ps1"
		}
		return filepath.Join(dir(), name)
	}
	ours := func(p string) bool {
		b, err := os.ReadFile(p)
		return err == nil && strings.Contains(string(b), "vibetime")
	}
	install := func(bin string) ([]string, error) {
		var touched []string
		for _, n := range clineHookNames {
			p := file(n)
			if exists(p) && !ours(p) {
				fmt.Fprintf(os.Stderr, "  cline: %s exists and is not ours, skipped\n", p)
				continue
			}
			var src string
			if runtime.GOOS == "windows" {
				src = "# vibetime hook\r\n[Console]::In.ReadToEnd() | & '" + strings.ReplaceAll(bin, "'", "''") +
					"' hook cline --event " + n + "\r\n"
			} else {
				src = "#!/bin/sh\n# vibetime hook\nexec '" + strings.ReplaceAll(bin, "'", `'\''`) +
					"' hook cline --event " + n + "\n"
			}
			if err := writeFileAtomic(p, []byte(src), 0o755); err != nil {
				return touched, err
			}
			os.Chmod(p, 0o755)
			touched = append(touched, p)
		}
		return touched, nil
	}
	uninstall := func() ([]string, error) {
		var touched []string
		for _, n := range clineHookNames {
			if p := file(n); ours(p) {
				if err := os.Remove(p); err != nil {
					return touched, err
				}
				touched = append(touched, p)
			}
		}
		return touched, nil
	}
	installed := func() bool {
		for _, n := range clineHookNames {
			if ours(file(n)) {
				return true
			}
		}
		return false
	}
	return integrationFns{install, uninstall, installed}
}

// openPluginFns writes an Open Plugins (open-plugins.com) dir with a Claude-style hooks/hooks.json.
func openPluginFns(dir func() string, agent string, events []string) integrationFns {
	manifest := func() string { return filepath.Join(dir(), "plugin.json") }
	hooks := func() string { return filepath.Join(dir(), "hooks", "hooks.json") }
	install := func(bin string) ([]string, error) {
		m := obj("name", "vibetime", "version", Version, "description", "VibeTime activity tracking")
		ev := newOMap()
		for _, e := range events {
			ev.Set(e, []any{obj("hooks", []any{obj("type", "command", "command", hookCmd(bin, agent, e), "timeout", 15)})})
		}
		if err := writeGeneratedFile(manifest(), marshalOrdered(m)); err != nil {
			return nil, err
		}
		return []string{manifest(), hooks()}, writeGeneratedFile(hooks(), marshalOrdered(obj("hooks", ev)))
	}
	uninstall := func() ([]string, error) {
		if !exists(dir()) {
			return nil, nil
		}
		return []string{dir()}, os.RemoveAll(dir())
	}
	return integrationFns{install, uninstall, func() bool { return exists(hooks()) }}
}

// yamlEnableListItem ensures item is in the list top.child (block style), e.g. plugins.enabled.
func yamlEnableListItem(text, top, child, item string) string {
	lines := strings.Split(text, "\n")
	if text == "" {
		lines = nil
	}
	ti, inline := yamlTopKey(lines, top)
	if ti < 0 {
		for len(lines) > 0 && strings.TrimSpace(lines[len(lines)-1]) == "" {
			lines = lines[:len(lines)-1]
		}
		return strings.Join(append(lines, top+":", "  "+child+":", "    - "+item), "\n") + "\n"
	}
	if inline {
		lines[ti] = top + ":"
	}
	end := yamlBlockEnd(lines, ti)
	itemRe := regexp.MustCompile(`^\s*-\s*['"]?` + regexp.QuoteMeta(item) + `['"]?\s*(#.*)?$`)
	childRe := regexp.MustCompile(`^(\s+)` + regexp.QuoteMeta(child) + `:\s*(\[(.*)\])?\s*(#.*)?$`)
	for i := ti + 1; i < end; i++ {
		m := childRe.FindStringSubmatch(strings.TrimRight(lines[i], "\r"))
		if m == nil {
			continue
		}
		if m[2] != "" { // flow list: enabled: [a, b]
			for _, x := range strings.Split(m[3], ",") {
				if strings.Trim(strings.TrimSpace(x), `'"`) == item {
					return text
				}
			}
			parts := []string{item}
			if strings.TrimSpace(m[3]) != "" {
				parts = append(parts, strings.TrimSpace(m[3]))
			}
			lines[i] = m[1] + child + ": [" + strings.Join(parts, ", ") + "]"
			return strings.Join(lines, "\n")
		}
		pad, first := m[1]+"  ", true
		for j := i + 1; j < len(lines); j++ {
			t := strings.TrimSpace(lines[j])
			if t == "" || strings.HasPrefix(t, "#") {
				continue
			}
			if !strings.HasPrefix(t, "-") || indentOf(lines[j]) < len(m[1]) {
				break
			}
			if first {
				pad, first = lines[j][:indentOf(lines[j])], false
			}
			if itemRe.MatchString(strings.TrimRight(lines[j], "\r")) {
				return text
			}
		}
		out := append([]string{}, lines[:i+1]...)
		out = append(out, pad+"- "+item)
		return strings.Join(append(out, lines[i+1:]...), "\n")
	}
	ind := "  "
	if end > ti+1 {
		for j := ti + 1; j < end; j++ {
			if t := strings.TrimSpace(lines[j]); t != "" && !strings.HasPrefix(t, "#") {
				ind = lines[j][:indentOf(lines[j])]
				break
			}
		}
	}
	out := append([]string{}, lines[:ti+1]...)
	out = append(out, ind+child+":", ind+ind+"- "+item)
	return strings.Join(append(out, lines[ti+1:]...), "\n")
}

// withMCP installs hooks plus an MCP tracker (for hosts where only some surfaces run hooks).
func withMCP(id string, hooks integrationFns, t *mcpTarget) integrationFns {
	return integrationFns{
		install: func(bin string) ([]string, error) {
			p1, err := hooks.install(bin)
			if err != nil {
				return p1, err
			}
			p2, err := t.install(bin, id)
			return append(p1, p2), err
		},
		uninstall: func() ([]string, error) {
			p, err := hooks.uninstall()
			if e := t.uninstall(); e != nil {
				err = e
			}
			return append(p, t.path), err
		},
		installed: func() bool { return hooks.installed() || t.present() },
	}
}

var rovoEvents = []string{"on_session_start", "on_user_prompt", "on_tool_end", "on_complete", "on_error", "on_session_end"}

// rovoItems splits the eventHooks.events block list: returns the events line index, the
// item indent and [start,end) line ranges of the items.
func rovoItems(lines []string) (ev int, ind string, items [][2]int) {
	top, _ := yamlTopKey(lines, "eventHooks")
	if top < 0 {
		return -1, "", nil
	}
	end := yamlBlockEnd(lines, top)
	re := regexp.MustCompile(`^(\s+)events:\s*(#.*)?$`)
	ev = -1
	for i := top + 1; i < end; i++ {
		if m := re.FindStringSubmatch(strings.TrimRight(lines[i], "\r")); m != nil {
			ev, ind = i, m[1]+"  "
			break
		}
	}
	if ev < 0 {
		return -1, "", nil
	}
	keyInd := len(ind) - 2
	first := true
	for j := ev + 1; j < len(lines); j++ {
		t := strings.TrimSpace(lines[j])
		if t == "" || strings.HasPrefix(t, "#") {
			continue
		}
		n, isItem := indentOf(lines[j]), strings.HasPrefix(t, "- ")
		if first {
			if !isItem || n < keyInd {
				break
			}
			ind, first = lines[j][:n], false
		}
		switch {
		case isItem && n == len(ind):
			items = append(items, [2]int{j, j + 1})
		case n > len(ind):
			items[len(items)-1][1] = j + 1
		default:
			return ev, ind, items
		}
	}
	return ev, ind, items
}

func rovoRemoveHooks(text string) string {
	lines := strings.Split(text, "\n")
	_, _, items := rovoItems(lines)
	for k := len(items) - 1; k >= 0; k-- {
		it := items[k]
		if strings.Contains(strings.Join(lines[it[0]:it[1]], "\n"), " hook rovodev --event ") {
			lines = append(lines[:it[0]], lines[it[1]:]...)
		}
	}
	return strings.Join(lines, "\n")
}

func rovoSetHooks(text, bin string) (string, error) {
	text = rovoRemoveHooks(text)
	lines := strings.Split(text, "\n")
	if text == "" {
		lines = nil
	}
	ev, ind, items := rovoItems(lines)
	if ev < 0 {
		if top, _ := yamlTopKey(lines, "eventHooks"); top >= 0 {
			return text, fmt.Errorf("~/.rovodev/config.yml: eventHooks has no block-style events: list, add one or remove eventHooks")
		}
		for len(lines) > 0 && strings.TrimSpace(lines[len(lines)-1]) == "" {
			lines = lines[:len(lines)-1]
		}
		lines = append(lines, "eventHooks:", "  events:")
		ev, ind = len(lines)-1, "    "
	}
	taken := map[string]bool{}
	nameRe := regexp.MustCompile(`^\s*-?\s*name:\s*['"]?([a-z_]+)`)
	for _, it := range items {
		for _, l := range lines[it[0]:it[1]] {
			if m := nameRe.FindStringSubmatch(l); m != nil {
				taken[m[1]] = true
			}
		}
	}
	var block []string
	for _, e := range rovoEvents {
		if taken[e] {
			fmt.Fprintf(os.Stderr, "  rovodev: you already hook %s (Rovo Dev runs one hook per event), skipped\n", e)
			continue
		}
		block = append(block, ind+"- name: "+e, ind+"  commands:", ind+"    - command: "+yamlQuote(hookCmd(bin, "rovodev", e)))
	}
	out := append([]string{}, lines[:ev+1]...)
	out = append(out, block...)
	out = append(out, lines[ev+1:]...)
	s := strings.Join(out, "\n")
	if !strings.HasSuffix(s, "\n") {
		s += "\n"
	}
	return s, nil
}

// scriptHookFns: an executable hook script at a fixed path (Xum's tool_post). A user's own script
// is never replaced.
func scriptHookFns(path, agent, event string) integrationFns {
	ours := func() bool {
		b, err := os.ReadFile(path)
		return err == nil && strings.Contains(string(b), "# vibetime hook")
	}
	install := func(bin string) ([]string, error) {
		if exists(path) && !ours() { // the user's own script: keep it (MCP still tracks the session)
			return nil, nil
		}
		src := "#!/usr/bin/env bash\n# vibetime hook (managed by `vibetime setup`)\n" +
			shQuote(filepath.ToSlash(bin)) + " hook " + agent + " --event " + event + " </dev/null >/dev/null 2>&1\nexit 0\n"
		if b, err := os.ReadFile(path); err == nil && string(b) == src {
			return []string{path}, nil
		}
		return []string{path}, writeFileAtomic(path, []byte(src), 0o755)
	}
	uninstall := func() ([]string, error) {
		if !ours() {
			return nil, nil
		}
		return []string{path}, os.Remove(path)
	}
	return integrationFns{install, uninstall, ours}
}

func shQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'" }

// warpCLIDir: config dir of the standalone Warp Agent CLI.
func warpCLIDir() string {
	switch runtime.GOOS {
	case "darwin":
		return h(".warp_cli")
	case "windows":
		if la := os.Getenv("LOCALAPPDATA"); la != "" {
			return filepath.Join(la, "warp", "Warp", "config", "cli")
		}
	}
	return xdgConfig("warp-terminal", "cli")
}

var poolEvents = []string{"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}

const poolMark = " hook pool --event "

// yamlItemEnd: index after the list item starting at lines[i] ("- ...").
func yamlItemEnd(lines []string, i int) int {
	ind := indentOf(lines[i])
	last := i
	for j := i + 1; j < len(lines); j++ {
		t := strings.TrimSpace(lines[j])
		if t == "" || strings.HasPrefix(t, "#") {
			continue
		}
		if indentOf(lines[j]) <= ind {
			break
		}
		last = j
	}
	return last + 1
}

// nextContent: index of the next non-blank, non-comment line after i (or len).
func nextContent(lines []string, i int) int {
	for j := i + 1; j < len(lines); j++ {
		if t := strings.TrimSpace(lines[j]); t != "" && !strings.HasPrefix(t, "#") {
			return j
		}
	}
	return len(lines)
}

// poolEventKey finds "<Event>:" directly under the hooks block; children: its item lines.
func poolEventKey(lines []string, top int, ev string) (idx int, inlineEmpty bool) {
	re := regexp.MustCompile(`^(\s+)` + regexp.QuoteMeta(ev) + `:\s*(\[\s*\])?\s*(#.*)?$`)
	end := yamlBlockEnd(lines, top)
	for i := top + 1; i < end; i++ {
		if m := re.FindStringSubmatch(strings.TrimRight(lines[i], "\r")); m != nil {
			return i, m[2] != ""
		}
	}
	return -1, false
}

// poolEventEnd: index after the event key and its list (dash lines may sit at the key's indent).
func poolEventEnd(lines []string, k int) int {
	ind := indentOf(lines[k])
	end := k + 1
	for j := nextContent(lines, k); j < len(lines); j = nextContent(lines, j-1) {
		n := indentOf(lines[j])
		dash := strings.HasPrefix(strings.TrimSpace(lines[j]), "-")
		if n < ind || n == ind && !dash {
			break
		}
		j = yamlItemEnd(lines, j)
		end = j
	}
	return end
}

func poolRemoveHooks(text string) string { return poolStrip(text, true) }

// poolStrip drops our hook items; dropEmpty also removes event keys (and hooks) left empty.
func poolStrip(text string, dropEmpty bool) string {
	lines := strings.Split(text, "\n")
	top, _ := yamlTopKey(lines, "hooks")
	if top < 0 || !strings.Contains(text, poolMark) {
		return text
	}
	for _, ev := range poolEvents {
		k, _ := poolEventKey(lines, top, ev)
		if k < 0 {
			continue
		}
		end := poolEventEnd(lines, k)
		kept := false
		for i := k + 1; i < end; {
			if !strings.HasPrefix(strings.TrimSpace(lines[i]), "-") {
				i++
				continue
			}
			j := yamlItemEnd(lines, i)
			if strings.Contains(strings.Join(lines[i:j], "\n"), poolMark) {
				lines = append(lines[:i], lines[j:]...)
				end -= j - i
				continue
			}
			kept = true
			i = j
		}
		if !kept && dropEmpty {
			lines = append(lines[:k], lines[end:]...)
		}
	}
	if dropEmpty && yamlBlockEnd(lines, top) == top+1 {
		lines = append(lines[:top], lines[top+1:]...)
	}
	return strings.Join(lines, "\n")
}

func poolSetHooks(text, bin string) (string, error) {
	text = poolStrip(text, false)
	lines := strings.Split(text, "\n")
	if text == "" {
		lines = nil
	}
	top, inline := yamlTopKey(lines, "hooks")
	if top < 0 {
		if regexp.MustCompile(`(?m)^hooks:`).MatchString(text) {
			return text, fmt.Errorf("~/.config/poolside/settings.yaml: hooks is not a block-style map, convert it or remove it")
		}
		for len(lines) > 0 && strings.TrimSpace(lines[len(lines)-1]) == "" {
			lines = lines[:len(lines)-1]
		}
		lines = append(lines, "hooks:")
		top = len(lines) - 1
	} else if inline {
		lines[top] = "hooks:"
	}
	ind := "  "
	if j := nextContent(lines, top); j < len(lines) && indentOf(lines[j]) > 0 {
		ind = strings.Repeat(" ", indentOf(lines[j]))
	}
	for _, ev := range poolEvents {
		item := func(d string) []string {
			return []string{d + "- name: vibetime", d + "  matcher: '*'",
				d + "  command: " + yamlQuote(hookCmd(bin, "pool", ev)), d + "  timeout: 10"}
		}
		k, empty := poolEventKey(lines, top, ev)
		if k < 0 {
			end := yamlBlockEnd(lines, top)
			block := append([]string{ind + ev + ":"}, item(ind+"  ")...)
			lines = append(lines[:end], append(block, lines[end:]...)...)
			continue
		}
		kind := lines[k][:indentOf(lines[k])]
		d := kind + "  "
		if empty {
			lines[k] = kind + ev + ":"
		} else if j := nextContent(lines, k); j < len(lines) && strings.HasPrefix(strings.TrimSpace(lines[j]), "-") && indentOf(lines[j]) >= len(kind) {
			d = lines[j][:indentOf(lines[j])]
		} else if j < len(lines) && indentOf(lines[j]) > len(kind) {
			return text, fmt.Errorf("~/.config/poolside/settings.yaml: hooks.%s is not a block list", ev)
		}
		lines = append(lines[:k+1], append(item(d), lines[k+1:]...)...)
	}
	s := strings.Join(lines, "\n")
	if !strings.HasSuffix(s, "\n") {
		s += "\n"
	}
	return s, nil
}
