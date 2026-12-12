package main

import (
	"bytes"
	"crypto/sha1"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"regexp"
	"strings"
	"time"
)

// One adapter for every hook-capable tool: event names and payload fields differ,
// the meaning is the same (prompt / tool / turn end / session start+end).

var hookKinds = map[string]string{
	// Claude Code, Codex, Copilot CLI, GitLab Duo, Qwen Code (Claude-compatible)
	"SessionStart": "session_start", "SessionEnd": "session_end", "UserPromptSubmit": "prompt",
	"PostToolUse": "tool", "PostToolUseFailure": "tool", "Stop": "turn_end", "SubagentStop": "subagent_stop",
	"PostModelRequest": "usage", "PostLLMCall": "usage",
	// Gemini CLI
	"BeforeAgent": "prompt", "AfterTool": "tool", "AfterAgent": "turn_end",
	// Cursor / Copilot camelCase
	"sessionStart": "session_start", "sessionEnd": "session_end", "beforeSubmitPrompt": "prompt",
	"userPromptSubmitted": "prompt", "postToolUse": "tool", "postToolUseFailure": "tool",
	"afterFileEdit": "file", "stop": "turn_end", "agentStop": "turn_end", "subagentStop": "subagent_stop",
	// Windsurf
	"pre_user_prompt": "prompt", "post_write_code": "file", "post_read_code": "tool",
	"post_run_command": "tool", "post_mcp_tool_use": "tool", "post_cascade_response": "turn_end",
	// Antigravity
	"PreInvocation": "tick", "PostInvocation": "tick",
	// Augment (PromptSubmit), Kiro CLI 2.x (camelCase)
	"PromptSubmit": "prompt", "agentSpawn": "session_start", "AgentSpawn": "session_start",
	"userPromptSubmit": "prompt",
	// Crush
	// Cline (VS Code / JetBrains)
	"TaskStart": "session_start", "TaskResume": "session_start", "TaskComplete": "turn_end", "TaskCancel": "turn_end",
	"TurnStart": "prompt", "TurnEnd": "turn_end", "StopFailure": "turn_end", "Interrupt": "turn_end",
	// Rovo Dev CLI
	"on_session_start": "session_start", "on_user_prompt": "prompt", "on_tool_end": "tool",
	"on_complete": "turn_end", "on_error": "turn_end", "on_session_end": "session_end",
	// Mistral Vibe
	"post_tool": "tool", "post_agent": "turn_end",
}

type sessState struct {
	TurnStart int64            `json:"turn_start,omitempty"`
	Offsets   map[string]int64 `json:"offsets,omitempty"` // transcript path -> bytes consumed
	Seen      []string         `json:"seen,omitempty"`    // counted message ids (bounded)
	Model     string           `json:"model,omitempty"`
	Version   string           `json:"version,omitempty"`
	Titled    bool             `json:"titled,omitempty"`
	Cwd       string           `json:"cwd,omitempty"`
}

func statePath(agent, session string) string {
	h := sha1.Sum([]byte(session))
	return vtPath("state", agent+"-"+hex.EncodeToString(h[:8])+".json")
}

func loadState(agent, session string) *sessState {
	s := &sessState{}
	if b, err := os.ReadFile(statePath(agent, session)); err == nil {
		_ = json.Unmarshal(b, s)
	}
	if s.Offsets == nil {
		s.Offsets = map[string]int64{}
	}
	return s
}

func (s *sessState) save(agent, session string) {
	b, _ := json.Marshal(s)
	_ = os.MkdirAll(vtPath("state"), 0o700)
	_ = writeFileAtomic(statePath(agent, session), b, 0o600)
}

func (s *sessState) finishTurn(ts int64) int64 {
	start := s.TurnStart
	s.TurnStart = 0
	if elapsed := ts - start; start > 0 && elapsed > 0 && elapsed < 6*3600_000 {
		return elapsed
	}
	return 0
}

func (s *sessState) seen(id string) bool {
	for _, x := range s.Seen {
		if x == id {
			return true
		}
	}
	return false
}

func (s *sessState) markSeen(id string) {
	s.Seen = append(s.Seen, id)
	if len(s.Seen) > 400 {
		s.Seen = s.Seen[len(s.Seen)-400:]
	}
}

// hookOutput is what each tool expects on stdout from a successful hook.
func hookOutput(agent, event string) string {
	switch agent {
	case "cursor", "firebender":
		if event == "beforeSubmitPrompt" {
			return `{"continue":true}`
		}
		return `{}`
	case "gemini-cli", "antigravity", "tabnine":
		return `{}`
	case "cline":
		return `{"cancel":false}`
	}
	return "" // Claude Code, Codex, Copilot, Duo, Windsurf: no output (stdout may become context)
}

// jcode and OpenHarness use environment variables; their stdin may be a TTY.
func readHookPayload(agent string, stdin io.Reader) map[string]any {
	var raw []byte
	switch agent {
	case "jcode":
		raw = []byte(os.Getenv("JCODE_HOOK_PAYLOAD"))
	case "openharness":
		raw = []byte(os.Getenv("OPENHARNESS_HOOK_PAYLOAD"))
	default:
		raw, _ = io.ReadAll(io.LimitReader(stdin, 32<<20))
	}
	var payload map[string]any
	if agent == "codewhale" {
		_ = json.Unmarshal(raw, &payload)
	} else if len(raw) > 0 {
		_ = json.NewDecoder(bytes.NewReader(raw)).Decode(&payload)
	}
	if payload == nil {
		payload = map[string]any{}
	}
	// Codewhale only supplies stdin for some events. Overlay its environment
	// directly instead of serializing and parsing the same JSON a second time.
	if agent == "codewhale" {
		for k, env := range map[string]string{"session_id": "DEEPSEEK_SESSION_ID", "cwd": "DEEPSEEK_WORKSPACE",
			"model": "DEEPSEEK_MODEL", "tool_name": "DEEPSEEK_TOOL_NAME", "prompt": "DEEPSEEK_MESSAGE"} {
			if v := os.Getenv(env); v != "" {
				payload[k] = v
			}
		}
	}
	return payload
}

// Several other tools also run ~/.claude/settings.json hooks. Attribute such
// events to the actual host, or suppress them when its own connector is active.
func claudeHookAgent(cfg *Config, payload map[string]any) string {
	var host string
	switch {
	case str(payload, "cursor_version") != "":
		host = "cursor"
	case os.Getenv("DEVIN_PROJECT_DIR") != "":
		host = "devin"
	case os.Getenv("GROK_SESSION_ID") != "":
		host = "grok-build"
	case os.Getenv("KODE_PROJECT_DIR") != "":
		host = "kode"
	case os.Getenv("CONTINUE_PROJECT_DIR") != "":
		host = "continue"
	case payload["workspace_roots"] != nil:
		host = "trae"
	case claudeDesktopEntry(payload):
		return "claude-desktop-code"
	default:
		return "claude-code"
	}
	if cfg.hasTracking(host) || (host == "trae" && cfg.hasTracking("trae-cn")) {
		return ""
	}
	return host
}

func cmdHook(args []string) error {
	if len(args) == 0 {
		return errors.New("usage: vibetime hook <agent> --event <Event>")
	}
	agent := args[0]
	fs := flag.NewFlagSet("hook", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	event := fs.String("event", "", "hook event name")
	_ = fs.Parse(args[1:])

	payload := readHookPayload(agent, os.Stdin)
	ev := *event
	if ev == "" {
		ev = str(payload, "hook_event_name", "hookEventName", "agent_action_name", "event_type", "event")
	}
	out := hookOutput(agent, ev)
	defer func() {
		if out != "" {
			fmt.Println(out)
		}
	}()

	cfg := loadConfig()
	if agent == "claude-code" {
		agent = claudeHookAgent(cfg, payload)
		if agent == "" {
			return nil // handled by the host's own hooks
		}
	}
	// Rovo Dev nests event details under attributes (tool_input: {tool_name, args}).
	if agent == "rovodev" {
		if a, ok := payload["attributes"].(map[string]any); ok {
			if ti, ok := a["tool_input"].(map[string]any); ok {
				payload["tool_name"], payload["tool_input"] = ti["tool_name"], ti["args"]
			}
			for k, v := range a {
				if _, dup := payload[k]; !dup && k != "tool_input" {
					payload[k] = v
				}
			}
		}
	}
	// Kiro CLI and Kiro IDE share ~/.kiro/hooks: hooks started by the IDE belong to Kiro IDE.
	if agent == "kiro-cli" && editorHost() {
		agent = "kiro"
	}
	// Xum passes tool data in env vars: XUM_TOOL, the full input in the file XUM_TOOL_INPUT_PATH.
	if agent == "xum" {
		payload["tool_name"] = os.Getenv("XUM_TOOL")
		in := map[string]any{}
		if b, err := os.ReadFile(os.Getenv("XUM_TOOL_INPUT_PATH")); err == nil {
			_ = json.Unmarshal(b, &in)
		}
		if fp, ok := in["filePath"]; ok && in["file_path"] == nil {
			in["file_path"] = fp
		}
		payload["tool_input"] = in
	}
	// Cline: the VS Code / JetBrains extension and the Cline SDK (CLI, Kanban, Desktop) both run
	// ~/Documents/Cline/Hooks; SDK payloads carry sessionContext and the CLI has its own plugin.
	if agent == "cline" {
		if _, sdk := payload["sessionContext"]; sdk {
			if cfg.hasTracking("cline-cli") {
				return nil
			}
			agent = "cline-cli"
		}
		for _, k := range []string{"postToolUse", "userPromptSubmit", "taskStart", "taskResume", "taskComplete", "taskCancel"} {
			if m, ok := payload[k].(map[string]any); ok {
				for kk, v := range m {
					if _, have := payload[kk]; !have {
						payload[kk] = v
					}
				}
			}
		}
		if _, ok := payload["tool_input"]; !ok && payload["parameters"] != nil {
			payload["tool_input"] = payload["parameters"]
		}
		if m, ok := payload["model"].(map[string]any); ok {
			if s := str(m, "slug"); s != "" && s != "unknown" {
				if pr := str(m, "provider"); pr != "" && pr != "unknown" {
					s = pr + "/" + s
				}
				payload["model"] = s
			} else {
				delete(payload, "model")
			}
		}
	}
	// VS Code, the Copilot app and Copilot CLI share one hook runtime and ~/.copilot/hooks:
	// hooks run by the editor's extension host belong to VS Code.
	if agent == "copilot" && editorHost() {
		agent = "vscode"
	}
	evs := hookEvents(cfg, agent, ev, payload)
	// GitLab Duo's hooks are thin (no prompt, and PreToolUse only runs outside
	// --dangerously-skip-permissions), so a running session is tailed from the
	// local archive, and the finished one is pulled (archive or `duo export`).
	if agent == "gitlab-duo" {
		if ev == "SessionStart" {
			pid, _ := agentProcess()
			spawnDuoWatch(str(payload, "session_id", "sessionId"), str(payload, "cwd"), pid)
		}
		if ev == "SessionEnd" {
			session := str(payload, "session_id", "sessionId")
			// Stop the live watcher; the detached ingest does the final pass.
			_ = writeFileAtomic(duoDoneMarker(session), []byte("1"), 0o600)
			spawnDuoIngest(session, str(payload, "cwd"))
		}
	}
	if len(evs) == 0 {
		return nil
	}
	if err := enqueue(cfg, evs); err != nil {
		return err
	}
	urgent := false
	for i := range evs {
		if evs[i].Type == "session_end" || evs[i].Type == "turn_end" {
			urgent = true
			break
		}
	}
	maybeSpawnFlush(urgent)
	return nil
}

func firstString(v any) string {
	if arr, ok := v.([]any); ok && len(arr) > 0 {
		if s, ok := arr[0].(string); ok {
			return s
		}
	}
	if s, ok := v.(string); ok {
		return s
	}
	return ""
}

func parseTS(v any) int64 {
	switch t := v.(type) {
	case float64:
		if t > 1e14 { // microseconds
			return int64(t / 1000)
		}
		if t > 1e11 {
			return int64(t)
		}
		if t > 1e8 {
			return int64(t * 1000)
		}
	case string:
		for _, layout := range []string{time.RFC3339Nano, time.RFC3339, "2006-01-02T15:04:05.000Z", "2006-01-02 15:04:05"} {
			if tm, err := time.Parse(layout, t); err == nil {
				return tm.UnixMilli()
			}
		}
	}
	return 0
}

var userRequestRe = regexp.MustCompile(`(?s)<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>`)

func titleFromPrompt(p string) string {
	if m := userRequestRe.FindStringSubmatch(p); m != nil {
		p = m[1]
	}
	p = strings.Join(strings.Fields(p), " ")
	return truncate(p, 80)
}

// hookEvents converts one hook invocation into vibetime events.
func hookEvents(cfg *Config, agent, hookEvent string, p map[string]any) []Event {
	kind := hookKinds[hookEvent]
	if (agent == "junie" || agent == "gitlab-duo") && hookEvent == "PreToolUse" { // no PostToolUse there yet
		kind = "tool"
	}
	tinfo := sub(p, "tool_info") // windsurf
	session := str(p, "session_id", "sessionId", "conversation_id", "conversationId", "trajectory_id", "thread_id", "taskId")
	if agent == "letta" || agent == "junie" || agent == "xum" || session == "" {
		// Letta omits the id from most hooks: key the session by the agent process.
		session = hostSession(session)
	}
	if sid := os.Getenv("MUSE_SESSION_ID"); agent == "muse-code" && sid != "" {
		session = sid // top-level chat: subagents and side checks carry their own session_id
	}
	cwd := str(p, "cwd", "working_directory", "working_dir")
	if cwd == "" {
		cwd = firstNonEmpty(firstString(p["workspace_roots"]), firstString(p["workspacePaths"]),
			firstString(p["workspaceRoots"]), str(tinfo, "cwd"), os.Getenv("DEVIN_PROJECT_DIR"))
	}
	if cwd == "" && (agent == "aider" || agent == "openharness" || agent == "claw-code" || agent == "xum") { // aider runs the command in its own directory
		cwd, _ = os.Getwd()
	}
	st := loadState(agent, session)
	if cwd == "" {
		cwd = st.Cwd
	} else {
		st.Cwd = cwd
	}
	if cwd == "" && agent == "goose" { // working_dir only rides on tool events
		cwd, _ = os.Getwd()
	}
	model := str(p, "model", "model_name", "modelName", "model_id")
	if m, ok := p["model"].(map[string]any); ok { // {id, display_name}
		model = str(m, "id", "name", "display_name")
	}
	if model == "" && agent == "autohand" { // model only in the environment
		model = os.Getenv("HOOK_MODEL")
	}
	if model == "auto" || model == "Unknown" || model == "unknown" || model == "default" {
		model = ""
	}
	if model != "" {
		st.Model = model
	}
	if v := str(p, "cursor_version", "agent_version", "client_version"); v != "" {
		st.Version = v
	}
	ts := parseTS(p["timestamp"])
	if ts == 0 || ts > nowMs()+60_000 {
		ts = nowMs()
	}
	e := Event{TS: ts, Agent: agent, Integration: "hook", Session: session, Cwd: cwd, Model: model,
		AgentVersion: st.Version, Machine: cfg.machine()}
	e.ParentSession = str(p, "parent_session_id", "parentSessionId")
	defer st.save(agent, session)

	if agent == "antigravity" {
		return antigravityEvents(e, hookEvent, p, st)
	}

	e.Type = kind
	switch kind {
	case "session_start":
		if src := str(p, "source"); src == "compact" {
			return nil
		}
		// don't re-count an old transcript when a session is resumed
		if tp := str(p, "transcript_path", "transcriptPath"); tp != "" {
			if fi, err := os.Stat(tp); err == nil {
				st.Offsets[tp] = fi.Size()
			}
		}
		if ip := str(p, "initialPrompt", "initial_prompt"); ip != "" {
			st.TurnStart = ts
		}

	case "prompt":
		prompt := str(p, "prompt", "userPrompt", "user_prompt", "user_message", "instruction", "message")
		if prompt == "" {
			prompt = str(tinfo, "user_prompt")
		}
		if !st.Titled && prompt != "" {
			e.Title = titleFromPrompt(prompt)
			st.Titled = e.Title != ""
		}
		st.TurnStart = ts

	case "tool", "file":
		tool := str(p, "tool_name", "toolName")
		var input any = p["tool_input"]
		if input == nil {
			input = p["toolArgs"]
		}
		if input == nil {
			input = p["toolInput"]
		}
		switch hookEvent { // windsurf / cursor specific shapes
		case "post_write_code":
			tool, input = "write_code", tinfo
		case "post_read_code":
			tool, input = "read_code", tinfo
		case "post_run_command":
			tool, input = "run_command", map[string]any{"command": str(tinfo, "command_line"), "cwd": str(tinfo, "cwd")}
		case "post_mcp_tool_use":
			tool = "mcp:" + str(tinfo, "mcp_server_name") + "/" + str(tinfo, "mcp_tool_name")
			input = tinfo["mcp_tool_arguments"]
		case "afterFileEdit":
			tool, input = "edit_file", map[string]any{"file_path": str(p, "file_path"), "edits": p["edits"]}
		}
		if tool == "" {
			tool = "tool"
		}
		if agent == "gitlab-duo" {
			// The same call is replayed from the session transcript at SessionEnd;
			// record its key so the replayed copy is not counted twice.
			st.markSeen(toolHash(tool, input))
		}
		e.IsWrite = kind == "file"
		e = toolEvent(e, tool, input)
		e.Type = kind
		if hookEvent == "PostToolUseFailure" || hookEvent == "postToolUseFailure" || isFailure(p) {
			e.Error = true
		}
		if st.TurnStart == 0 { // no prompt hook (Mistral Vibe) or it was missed
			st.TurnStart = ts
		}
		return []Event{e} // toolEvent already resolved the project using the tool's workdir

	case "usage": // codex PostModelRequest
		u := sub(p, "token_usage")
		if len(u) == 0 {
			u = sub(p, "usage")
		}
		tk := openAITokens(u)
		if tk.empty() {
			return nil
		}
		e.Tokens = tk

	case "turn_end":
		e.DurationMs = st.finishTurn(ts)
		if hookEvent == "StopFailure" {
			e.Error = true
		}
		if tp := str(p, "transcript_path", "transcriptPath"); tp != "" && claudeTranscript(agent) {
			tk, m, ver := claudeTranscriptUsage(tp, st, ts-e.DurationMs)
			if !tk.empty() {
				e.Tokens = tk
			}
			if m != "" {
				e.Model, st.Model = m, m
			}
			if ver != "" {
				e.AgentVersion, st.Version = ver, ver
			}
		}
		if e.Model == "" {
			e.Model = st.Model
		}

	case "subagent_stop":
		tp := str(p, "agent_transcript_path", "agentTranscriptPath")
		if tp == "" || !claudeTranscript(agent) {
			return nil
		}
		tk, m, _ := claudeTranscriptUsage(tp, st, 0)
		if tk.empty() {
			return nil
		}
		e.Type = "usage"
		e.Tokens, e.Model = tk, m

	case "session_end":
		st.TurnStart = 0

	default:
		return nil
	}
	fillProject(&e)
	return []Event{e}
}

func isFailure(p map[string]any) bool {
	if r, ok := p["tool_response"].(map[string]any); ok {
		if b, ok := r["success"].(bool); ok && !b {
			return true
		}
	}
	if str(sub(p, "tool_result"), "status") == "error" || str(p, "tool_status") == "failure" || str(p, "tool_error") != "" {
		return true // Letta, Mistral Vibe
	}
	return false
}

func openAITokens(u map[string]any) *Tokens {
	in := num(u, "input_tokens", "prompt_tokens", "input")
	cached := num(u, "cached_input_tokens", "cache_read_input_tokens", "cached_tokens")
	if d := sub(u, "input_tokens_details"); len(d) > 0 && cached == 0 {
		cached = num(d, "cached_tokens")
	}
	if cached > in {
		cached = in
	}
	return &Tokens{Input: in - cached, CacheRead: cached,
		Output:    num(u, "output_tokens", "completion_tokens", "output"),
		Reasoning: num(u, "reasoning_output_tokens", "reasoning_tokens")}
}

// ---------------------------------------------------------------- antigravity

// Antigravity hooks carry no tool details, so every hook just tails the conversation
// transcript and turns new steps into events with their real timestamps.
func antigravityEvents(base Event, hookEvent string, p map[string]any, st *sessState) []Event {
	var evs []Event
	tp := str(p, "transcriptPath", "transcript_path")
	if tp != "" {
		evs = append(evs, antigravityTranscript(base, tp, st)...)
	}
	switch hookEvent {
	case "Stop":
		e := base
		e.Type = "turn_end"
		e.DurationMs = st.finishTurn(base.TS)
		if e.Model == "" {
			e.Model = st.Model
		}
		if str(p, "error") != "" {
			e.Error = true
		}
		fillProject(&e)
		evs = append(evs, e)
	case "PostToolUse":
		if len(evs) == 0 { // transcript unavailable: still record activity
			e := base
			e.Type = "activity"
			fillProject(&e)
			evs = append(evs, e)
		}
	case "PreInvocation":
		if st.TurnStart == 0 {
			st.TurnStart = base.TS
		}
	}
	return evs
}

func antigravityTranscript(base Event, path string, st *sessState) []Event {
	lines, newOff := readNewLines(path, st.Offsets[path], 32<<20)
	st.Offsets[path] = newOff
	var evs []Event
	for _, l := range lines {
		var step map[string]any
		if json.Unmarshal(l, &step) != nil {
			continue
		}
		ts := parseTS(step["created_at"])
		if ts == 0 {
			ts = base.TS
		}
		idx := num(step, "step_index")
		switch str(step, "type") {
		case "USER_INPUT":
			e := base
			e.ID = fmt.Sprintf("agy-%s-%d", shortHash(base.Session), idx)
			e.TS, e.Type = ts, "prompt"
			if !st.Titled {
				e.Title = titleFromPrompt(str(step, "content"))
				st.Titled = e.Title != ""
			}
			st.TurnStart = ts
			fillProject(&e)
			evs = append(evs, e)
		case "PLANNER_RESPONSE":
			calls, _ := step["tool_calls"].([]any)
			for i, c := range calls {
				cm, _ := c.(map[string]any)
				if cm == nil {
					continue
				}
				args := map[string]any{}
				for k, v := range sub(cm, "args") {
					if s, ok := v.(string); ok {
						var dv any
						if json.Unmarshal([]byte(s), &dv) == nil {
							v = dv
						}
					}
					args[k] = v
				}
				e := base
				e.ID = fmt.Sprintf("agy-%s-%d-%d", shortHash(base.Session), idx, i)
				e.TS = ts
				e = toolEvent(e, str(cm, "name"), args)
				evs = append(evs, e)
			}
		}
	}
	return evs
}

func shortHash(s string) string {
	h := sha1.Sum([]byte(s))
	return hex.EncodeToString(h[:6])
}

// readNewLines returns complete lines appended after offset (and the new offset).
func readNewLines(path string, offset, max int64) ([][]byte, int64) {
	f, err := os.Open(path)
	if err != nil {
		return nil, offset
	}
	defer f.Close()
	fi, err := f.Stat()
	if err != nil {
		return nil, offset
	}
	if fi.Size() < offset { // truncated / rewritten
		offset = 0
	}
	if fi.Size()-offset > max {
		offset = fi.Size() - max
	}
	if _, err := f.Seek(offset, io.SeekStart); err != nil {
		return nil, offset
	}
	data, _ := io.ReadAll(f)
	end := bytes.LastIndexByte(data, '\n')
	if end < 0 {
		return nil, offset
	}
	lines := bytes.Split(data[:end], []byte{'\n'})
	out := lines[:0]
	for _, l := range lines {
		if l = bytes.TrimSpace(l); len(l) > 0 {
			out = append(out, l)
		}
	}
	return out, offset + int64(end) + 1
}

// ---------------------------------------------------------------- claude transcript

// claudeTranscriptUsage sums token usage of assistant messages appended since the last
// call (deduplicated by message id) and reports the latest model and CLI version.
// claudeTranscript: the agent writes Claude Code transcripts (~/.claude/projects/...).
func claudeTranscript(agent string) bool {
	return agent == "claude-code" || agent == "claude-desktop-code"
}

// claudeDesktopEntry: Claude Code was launched by Claude Desktop (Code tab). Claude Code
// sets CLAUDE_CODE_ENTRYPOINT (inherited by hooks) and writes it into every transcript line.
func claudeDesktopEntry(p map[string]any) bool {
	if e := os.Getenv("CLAUDE_CODE_ENTRYPOINT"); e != "" {
		return strings.HasPrefix(e, "claude-desktop")
	}
	tp := str(p, "transcript_path", "transcriptPath")
	if tp == "" {
		return false
	}
	f, err := os.Open(tp)
	if err != nil {
		return false
	}
	defer f.Close()
	buf := make([]byte, 256<<10)
	n, _ := io.ReadFull(f, buf)
	buf = buf[:n]
	const key = `"entrypoint":"`
	if i := bytes.Index(buf, []byte(key)); i >= 0 {
		return bytes.HasPrefix(buf[i+len(key):], []byte("claude-desktop"))
	}
	return false
}

func claudeTranscriptUsage(path string, st *sessState, since int64) (*Tokens, string, string) {
	lines, newOff := readNewLines(path, st.Offsets[path], 64<<20)
	st.Offsets[path] = newOff
	if since <= 0 {
		since = nowMs() - 30*60_000
	}
	since -= 60_000
	type usage struct{ in, out, cr, cw int64 }
	per := map[string]*usage{}
	var order []string
	model, version := "", ""
	for _, l := range lines {
		if !bytes.Contains(l, []byte(`"assistant"`)) && !bytes.Contains(l, []byte(`"version"`)) {
			continue
		}
		var e struct {
			Type      string `json:"type"`
			Version   string `json:"version"`
			Timestamp string `json:"timestamp"`
			Message   struct {
				ID    string `json:"id"`
				Model string `json:"model"`
				Usage struct {
					In  int64 `json:"input_tokens"`
					Out int64 `json:"output_tokens"`
					CR  int64 `json:"cache_read_input_tokens"`
					CW  int64 `json:"cache_creation_input_tokens"`
				} `json:"usage"`
			} `json:"message"`
		}
		if json.Unmarshal(l, &e) != nil {
			continue
		}
		if e.Version != "" {
			version = e.Version
		}
		if e.Type != "assistant" || e.Message.ID == "" || e.Message.Model == "<synthetic>" {
			continue
		}
		if t := parseTS(e.Timestamp); t > 0 && t < since {
			continue
		}
		if e.Message.Model != "" {
			model = e.Message.Model
		}
		if st.seen(e.Message.ID) {
			continue
		}
		u := per[e.Message.ID]
		if u == nil {
			u = &usage{}
			per[e.Message.ID] = u
			order = append(order, e.Message.ID)
		}
		u.in = max(u.in, e.Message.Usage.In)
		u.out = max(u.out, e.Message.Usage.Out)
		u.cr = max(u.cr, e.Message.Usage.CR)
		u.cw = max(u.cw, e.Message.Usage.CW)
	}
	tk := &Tokens{}
	for _, id := range order {
		u := per[id]
		tk.Input += u.in
		tk.Output += u.out
		tk.CacheRead += u.cr
		tk.CacheWrite += u.cw
		st.markSeen(id)
	}
	return tk, model, version
}
