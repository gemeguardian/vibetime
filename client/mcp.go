package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"time"
)

// A dependency-free MCP server (stdio, JSON-RPC 2.0, newline delimited).
//  - activity tracking for tools without hooks: watches the workspace roots and reports
//    file changes made while the agent is running (disabled when the agent has hooks).

type rpcMsg struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   json.RawMessage `json:"error,omitempty"`
}

type mcpServer struct {
	cfg       *Config
	agent     string
	forced    string // "track" | "no-track" | ""
	session   string
	out       *bufio.Writer
	mu        sync.Mutex
	tracking  bool
	watch     *watcher
	pending   int
	pmu       sync.Mutex
	cwd       string
	roots     bool
	rootReqID int
	version   string
}

var knownProtocols = map[string]bool{"2024-11-05": true, "2025-03-26": true, "2025-06-18": true, "2025-11-25": true}

func cmdMCP(args []string) error {
	fs := flag.NewFlagSet("mcp", flag.ExitOnError)
	agent := fs.String("agent", "", "agent id (default: from the MCP client name)")
	track := fs.Bool("track", false, "always track workspace activity")
	noTrack := fs.Bool("no-track", false, "never track activity")
	_ = fs.Parse(args)
	s := &mcpServer{cfg: loadConfig(), agent: *agent, session: "mcp-" + newID()[:12],
		out: bufio.NewWriter(os.Stdout)}
	if *track {
		s.forced = "track"
	} else if *noTrack {
		s.forced = "no-track"
	}
	s.cwd, _ = os.Getwd()
	if s.agent == "claw-code" || s.agent == "xum" { // same session as their tool hooks
		s.session = hostSession(s.session)
	}
	defer s.shutdown()

	r := bufio.NewReaderSize(os.Stdin, 1<<20)
	for {
		line, err := r.ReadBytes('\n')
		if len(bytes.TrimSpace(line)) > 0 {
			var m rpcMsg
			if json.Unmarshal(line, &m) == nil {
				s.handle(&m)
			}
		}
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
	}
}

func (s *mcpServer) send(v any) {
	b, _ := json.Marshal(v)
	s.mu.Lock()
	defer s.mu.Unlock()
	s.out.Write(b)
	s.out.WriteByte('\n')
	s.out.Flush()
}

func (s *mcpServer) reply(id json.RawMessage, result any) {
	s.send(map[string]any{"jsonrpc": "2.0", "id": id, "result": result})
}

func (s *mcpServer) fail(id json.RawMessage, code int, msg string) {
	s.send(map[string]any{"jsonrpc": "2.0", "id": id, "error": map[string]any{"code": code, "message": msg}})
}

func (s *mcpServer) handle(m *rpcMsg) {
	if m.Method == "" { // response to our roots/list request
		if len(m.Result) > 0 {
			var res struct {
				Roots []struct {
					URI string `json:"uri"`
				} `json:"roots"`
			}
			if json.Unmarshal(m.Result, &res) == nil {
				var dirs []string
				for _, r := range res.Roots {
					if p := uriPath(r.URI); p != "" {
						dirs = append(dirs, p)
					}
				}
				if len(dirs) > 0 {
					s.cwd = dirs[0]
					s.setRoots(dirs)
				}
			}
		}
		return
	}
	isRequest := len(m.ID) > 0 && string(m.ID) != "null"
	switch m.Method {
	case "initialize":
		var p struct {
			ProtocolVersion string `json:"protocolVersion"`
			Capabilities    struct {
				Roots *json.RawMessage `json:"roots"`
			} `json:"capabilities"`
			ClientInfo struct {
				Name    string `json:"name"`
				Version string `json:"version"`
			} `json:"clientInfo"`
		}
		_ = json.Unmarshal(m.Params, &p)
		if s.agent == "" {
			s.agent = s.cfg.agentFromClient(p.ClientInfo.Name)
		}
		s.version = p.ClientInfo.Version
		s.roots = p.Capabilities.Roots != nil
		pv := p.ProtocolVersion
		if !knownProtocols[pv] {
			pv = "2025-06-18"
		}
		s.reply(m.ID, map[string]any{
			"protocolVersion": pv,
			"capabilities":    map[string]any{},
			"serverInfo":      map[string]any{"name": "vibetime", "version": Version},
		})
	case "notifications/initialized":
		s.startTracking()
	case "notifications/roots/list_changed":
		s.requestRoots()
	case "ping":
		s.reply(m.ID, map[string]any{})
	case "tools/list":
		s.reply(m.ID, map[string]any{"tools": []any{}}) // tracking only, no tools
	case "resources/list":
		s.reply(m.ID, map[string]any{"resources": []any{}})
	case "resources/templates/list":
		s.reply(m.ID, map[string]any{"resourceTemplates": []any{}})
	case "prompts/list":
		s.reply(m.ID, map[string]any{"prompts": []any{}})
	case "logging/setLevel":
		s.reply(m.ID, map[string]any{})
	default:
		if isRequest {
			s.fail(m.ID, -32601, "method not found: "+m.Method)
		}
	}
}

var slugRe = regexp.MustCompile(`[^a-z0-9.-]+`)

func (c *Config) agentFromClient(name string) string {
	n := strings.ToLower(name)
	for _, f := range c.forks() {
		if strings.Contains(n, f) {
			return f
		}
	}
	for _, m := range []struct{ sub, id string }{
		{"claude-code", "claude-code"}, {"claude code", "claude-code"}, {"cursor", "cursor"},
		{"kilo", "kilo"}, {"qoder", "qoder"}, {"codebuddy", "codebuddy"}, {"letta", "letta"}, {"crush", "crush"},
		{"factory", "factory-droid"}, {"droid", "factory-droid"}, {"auggie", "augment"}, {"mistral", "mistral-vibe"},
		{"grok", "grok-cli"}, {"trae", "trae"}, {"kimi", "kimi-cli"},
		{"windsurf", "windsurf"}, {"codeium", "windsurf"}, {"antigravity", "antigravity"},
		{"gemini", "gemini-cli"}, {"codex", "codex"}, {"copilot", "copilot"}, {"visual studio code", "vscode"},
		{"vscode", "vscode"}, {"kiro", "kiro"}, {"zed", "zed"}, {"cline", "cline"}, {"roo", "roo-code"},
		{"opencode", "opencode"}, {"gitlab", "gitlab-duo"}, {"duo", "gitlab-duo"},
		{"qwen", "qwen-code"}, {"junie", "junie"}, {"jetbrains", "junie"}, {"amp", "amp"}, {"augment", "augment"},
		{"continue", "continue"}, {"goose", "goose"}, {"warp", "warp"}, {"devin", "devin"}, {"iflow", "iflow"},
		{"cortex", "cortex-code"}, {"tabnine", "tabnine"}, {"hermes", "hermes"}, {"mastra", "mastra-code"}, {"aider", "aider"},
	} {
		if strings.Contains(n, m.sub) {
			return m.id
		}
	}
	if n = strings.Trim(slugRe.ReplaceAllString(n, "-"), "-"); n != "" {
		return truncate(n, 40)
	}
	return "mcp-client"
}

func uriPath(uri string) string {
	u, err := url.Parse(uri)
	if err != nil || (u.Scheme != "file" && u.Scheme != "") {
		return ""
	}
	p := u.Path
	if runtime.GOOS == "windows" && len(p) > 2 && p[0] == '/' && p[2] == ':' {
		p = p[1:]
	}
	return filepath.FromSlash(p)
}

// ---------------------------------------------------------------- tracking

func (s *mcpServer) startTracking() {
	switch s.forced {
	case "track":
		s.tracking = true
	case "no-track":
		s.tracking = false
	default:
		s.tracking = !s.cfg.hasTracking(s.agent)
		// Kiro IDE and Kiro CLI share ~/.kiro/settings/mcp.json; the CLI has hooks.
		if s.agent == "kiro" && s.cfg.hasTracking("kiro-cli") && ancestorNamed("kiro-cli") {
			s.tracking = false
		}
		// Goose: lifecycle hooks arrived in 1.34; older releases track over MCP.
		if s.agent == "goose" && versionBefore(s.version, 1, 34) {
			s.tracking = true
		}
		// Continue: only cn runs hooks; the VS Code / JetBrains extension keeps tracking over MCP.
		if (s.agent == "continue" && (editorHost() || jetbrainsHost())) ||
			(s.agent == "junie" && jetbrainsHost() && !ancestorNamed("junie")) {
			s.tracking = true
		}
	}
	if !s.tracking || s.cfg.ServerURL == "" {
		s.tracking = false
		return
	}
	s.activity("session_start", nil)
	s.setRoots([]string{s.cwd})
	if s.roots {
		s.requestRoots()
	}
	go func() { // periodic flush of whatever is queued (also retries failed hook flushes)
		t := time.NewTicker(15 * time.Second)
		for range t.C {
			s.pmu.Lock()
			n := s.pending
			s.pending = 0
			s.pmu.Unlock()
			if n > 0 || len(queueFiles()) > 0 {
				_, _ = flush(s.cfg)
			}
		}
	}()
}

func (s *mcpServer) requestRoots() {
	if !s.roots {
		return
	}
	s.rootReqID++
	s.send(map[string]any{"jsonrpc": "2.0", "id": fmt.Sprintf("vt-roots-%d", s.rootReqID), "method": "roots/list"})
}

func (s *mcpServer) setRoots(dirs []string) {
	if !s.tracking {
		return
	}
	if s.watch == nil {
		w, err := newWatcher(func(path string) { s.activity("file", &path) })
		if err != nil {
			logError("mcp watcher: " + err.Error())
			return
		}
		s.watch = w
	}
	s.watch.setRoots(dirs)
}

func (s *mcpServer) activity(typ string, file *string) {
	if !s.tracking {
		return
	}
	e := Event{Agent: s.agent, AgentVersion: s.version, Integration: "mcp", Session: s.session, Type: typ,
		Cwd: s.cwd, Machine: s.cfg.machine()}
	if file != nil {
		e.IsWrite = true
		e.Files = []FileRef{{Path: *file, Project: projectRoot(*file, false)}}
	}
	fillProject(&e)
	if err := enqueue(s.cfg, []Event{e}); err != nil {
		logError("mcp enqueue: " + err.Error())
		return
	}
	s.pmu.Lock()
	s.pending++
	s.pmu.Unlock()
}

func (s *mcpServer) shutdown() {
	if s.watch != nil {
		s.watch.close()
	}
	if s.tracking {
		s.activity("session_end", nil)
		_, _ = flush(s.cfg)
	}
}

// versionBefore reports whether a "major.minor[...]" version is known and older than major.minor.
func versionBefore(v string, major, minor int) bool {
	var a, b int
	if n, _ := fmt.Sscanf(strings.TrimPrefix(v, "v"), "%d.%d", &a, &b); n < 2 {
		return false
	}
	return a < major || (a == major && b < minor)
}
