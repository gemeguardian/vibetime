package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestDiffCount(t *testing.T) {
	cases := []struct {
		a, b     string
		add, rem int
	}{
		{"a\nb\nc", "a\nB\nc", 1, 1},
		{"import os", "import os\nimport sys", 1, 0},
		{"", "x\ny\n", 2, 0},
		{"x\ny", "", 0, 2},
		{"same", "same", 0, 0},
	}
	for _, c := range cases {
		a, r := diffCount(c.a, c.b)
		if a != c.add || r != c.rem {
			t.Errorf("diffCount(%q,%q)=%d,%d want %d,%d", c.a, c.b, a, r, c.add, c.rem)
		}
	}
}

func TestToolEvent(t *testing.T) {
	dir := t.TempDir()
	proj := filepath.Join(dir, "proj")
	os.MkdirAll(filepath.Join(proj, ".git"), 0o755)
	os.WriteFile(filepath.Join(proj, ".git", "HEAD"), []byte("ref: refs/heads/feature/x\n"), 0o644)
	os.MkdirAll(filepath.Join(proj, "src"), 0o755)

	e := toolEvent(Event{Cwd: proj}, "Edit", map[string]any{"file_path": "src/main.rs", "old_string": "a", "new_string": "a\nb"})
	if len(e.Files) != 1 || e.Files[0].Path != filepath.Join(proj, "src/main.rs") || !e.IsWrite || e.LinesAdded != 1 {
		t.Fatalf("edit: %+v", e)
	}
	if e.Project != proj || e.Branch != "feature/x" {
		t.Fatalf("project/branch: %q %q", e.Project, e.Branch)
	}
	e = toolEvent(Event{}, "apply_patch", map[string]any{"command": []any{"apply_patch", "*** Begin Patch\n*** Update File: " + proj + "/a.go\n@@\n-x\n+y\n+z\n*** End Patch"}})
	if len(e.Files) != 1 || e.LinesAdded != 2 || e.LinesRemoved != 1 || !e.IsWrite {
		t.Fatalf("patch: %+v", e)
	}
	e = toolEvent(Event{Cwd: "/"}, "Bash", map[string]any{"command": "cd " + proj + " && cargo build"})
	if e.Command == "" || e.Project != proj {
		t.Fatalf("bash: %+v", e)
	}
	e = toolEvent(Event{}, "mcp__fs__write_file", map[string]any{"path": proj + "/x.py", "content": "a\nb\nc\n"})
	if !e.IsWrite || e.LinesAdded != 3 {
		t.Fatalf("mcp write: %+v", e)
	}
}

func TestProjectRoot(t *testing.T) {
	if r := projectRoot("/etc/nginx/nginx.conf", false); r != serverProject {
		t.Fatalf("etc: %q", r)
	}
	if r := projectRoot("/opt/SomeProj/a/b/c.go", false); r != "/opt/SomeProj" {
		t.Fatalf("opt: %q", r)
	}
	if r := projectRoot("/var/www/site/index.php", false); r != "/var/www/site" {
		t.Fatalf("www: %q", r)
	}
}

func TestOrderedJSONRoundTrip(t *testing.T) {
	src := "{\n  // comment\n  \"zeta\": 1,\n  \"alpha\": {\"b\": [1, 2,], \"a\": \"x // not a comment\"},\n}"
	v, err := parseOrdered([]byte(src))
	if err != nil {
		t.Fatal(err)
	}
	out := string(marshalOrdered(v))
	if strings.Index(out, "zeta") > strings.Index(out, "alpha") || !strings.Contains(out, "x // not a comment") {
		t.Fatalf("order/strings lost: %s", out)
	}
}

func TestClaudeStyleInstallUninstall(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	p := filepath.Join(t.TempDir(), "settings.json")
	orig := `{"theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify-send done"}]}]}}`
	os.WriteFile(p, []byte(orig), 0o644)
	f := claudeStyle(p, "claude-code", []string{"Stop", "PostToolUse"}, map[string]bool{"PostToolUse": true},
		func(ev, cmd string) *OMap { return obj("type", "command", "command", cmd) })
	for i := 0; i < 2; i++ { // idempotent
		if _, err := f.install("/x/vibetime"); err != nil {
			t.Fatal(err)
		}
	}
	b, _ := os.ReadFile(p)
	if strings.Count(string(b), "vibetime hook") != 2 || !strings.Contains(string(b), "notify-send") {
		t.Fatalf("install: %s", b)
	}
	if !f.installed() {
		t.Fatal("not detected as installed")
	}
	if _, err := f.uninstall(); err != nil {
		t.Fatal(err)
	}
	b, _ = os.ReadFile(p)
	if strings.Contains(string(b), "vibetime") || !strings.Contains(string(b), "notify-send") || strings.Contains(string(b), "PostToolUse") {
		t.Fatalf("uninstall: %s", b)
	}
}

func TestHookEventsClaude(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	cfg := &Config{Machine: "m"}
	p := map[string]any{"session_id": "s1", "cwd": "/opt/P", "prompt": "fix   the\nbug please"}
	evs := hookEvents(cfg, "claude-code", "UserPromptSubmit", p)
	if len(evs) != 1 || evs[0].Type != "prompt" || evs[0].Title != "fix the bug please" {
		t.Fatalf("prompt: %+v", evs)
	}
	tr := filepath.Join(t.TempDir(), "t.jsonl")
	os.WriteFile(tr, []byte(`{"type":"assistant","version":"2.1.9","message":{"id":"m1","model":"claude-opus-4-1","usage":{"input_tokens":10,"output_tokens":5,"cache_read_input_tokens":100}}}`+"\n"+
		`{"type":"assistant","message":{"id":"m1","model":"claude-opus-4-1","usage":{"input_tokens":10,"output_tokens":7,"cache_read_input_tokens":100}}}`+"\n"), 0o644)
	evs = hookEvents(cfg, "claude-code", "Stop", map[string]any{"session_id": "s1", "transcript_path": tr})
	if len(evs) != 1 || evs[0].Type != "turn_end" || evs[0].Tokens == nil || evs[0].Tokens.Output != 7 || evs[0].Tokens.CacheRead != 100 ||
		evs[0].Model != "claude-opus-4-1" || evs[0].AgentVersion != "2.1.9" || evs[0].Cwd != "/opt/P" {
		t.Fatalf("stop: %+v %+v", evs, evs[0].Tokens)
	}
	// second Stop must not count the same message again
	evs = hookEvents(cfg, "claude-code", "Stop", map[string]any{"session_id": "s1", "transcript_path": tr})
	if evs[0].Tokens != nil {
		t.Fatalf("double count: %+v", evs[0].Tokens)
	}
}

func TestAntigravityTranscript(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	tr := filepath.Join(t.TempDir(), "transcript.jsonl")
	os.WriteFile(tr, []byte(`{"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","created_at":"`+ago(120)+`","content":"<USER_REQUEST>\nfix proxy\n</USER_REQUEST>"}`+"\n"+
		`{"step_index":1,"source":"MODEL","type":"PLANNER_RESPONSE","created_at":"`+ago(100)+`","tool_calls":[{"name":"view_file","args":{"AbsolutePath":"\"/opt/P/main.go\""}}]}`+"\n"), 0o644)
	evs := hookEvents(&Config{}, "antigravity", "PostToolUse", map[string]any{"conversationId": "c1", "transcriptPath": tr, "workspacePaths": []any{"/opt/P"}})
	if len(evs) != 2 || evs[0].Type != "prompt" || evs[0].Title != "fix proxy" || evs[1].Files[0].Path != "/opt/P/main.go" {
		t.Fatalf("agy: %+v", evs)
	}
	evs = hookEvents(&Config{}, "antigravity", "Stop", map[string]any{"conversationId": "c1", "transcriptPath": tr})
	if len(evs) != 1 || evs[0].Type != "turn_end" || evs[0].DurationMs <= 0 {
		t.Fatalf("agy stop: %+v", evs)
	}
}

func ago(sec int) string {
	return time.Now().Add(-time.Duration(sec) * time.Second).UTC().Format(time.RFC3339)
}

func TestJSONCCommentBeforeClose(t *testing.T) {
	v, err := parseOrdered([]byte("{\"a\": \"x // not a comment\", // c\n /* b */ \"b\": [1, 2, /* z */ ], // t\n}"))
	if err != nil {
		t.Fatal(err)
	}
	o := v.(*OMap)
	if o.Str("a") != "x // not a comment" || len(o.Arr("b")) != 2 {
		t.Fatalf("bad parse: %s", marshalOrdered(o))
	}
}

func TestClaudeDesktopEntry(t *testing.T) {
	dir := t.TempDir()
	desk, cli := filepath.Join(dir, "d.jsonl"), filepath.Join(dir, "c.jsonl")
	os.WriteFile(desk, []byte(`{"type":"user","entrypoint":"claude-desktop"}`+"\n"), 0o644)
	os.WriteFile(cli, []byte(`{"type":"user","entrypoint":"cli"}`+"\n"), 0o644)
	t.Setenv("CLAUDE_CODE_ENTRYPOINT", "")
	if !claudeDesktopEntry(map[string]any{"transcript_path": desk}) {
		t.Error("desktop transcript not detected")
	}
	if claudeDesktopEntry(map[string]any{"transcript_path": cli}) || claudeDesktopEntry(map[string]any{}) {
		t.Error("cli session tagged as desktop")
	}
	t.Setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop-3p")
	if !claudeDesktopEntry(map[string]any{}) {
		t.Error("desktop env not detected")
	}
	t.Setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
	if claudeDesktopEntry(map[string]any{"transcript_path": desk}) {
		t.Error("env must win over transcript")
	}
}

// Plugins written by older versions still pass "cost"; it must not reach the server.
func TestOldPluginCostIsDropped(t *testing.T) {
	var e Event
	if err := json.Unmarshal([]byte(`{"type":"usage","session":"s","cost":1.25,"tokens":{"input":5}}`), &e); err != nil {
		t.Fatal(err)
	}
	b, _ := json.Marshal(e)
	if strings.Contains(string(b), "cost") || !strings.Contains(string(b), `"input":5`) {
		t.Fatalf("sent %s", b)
	}
}
