package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func writeDuoArchive(t *testing.T, home, session, body string) string {
	t.Helper()
	dir := filepath.Join(home, ".config", "gitlab", "duo", "sessions", "gitlab.com")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	p := filepath.Join(dir, session+".json")
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestDuoArchiveToEvents(t *testing.T) {
	home := testHome(t)
	session := "10809138"
	writeDuoArchive(t, home, session, `{
	  "version": 1, "sessionId": "10809138", "title": "Poe poem to track",
	  "elements": [
	    {"id":"u1","type":"message","role":"user","content":"help me turn a poem into a track","timestamp":1794000000000},
	    {"id":"a1","type":"message","role":"assistant","content":"sure","timestamp":1794000030000},
	    {"id":"t1","type":"tool","name":"run_command","input":{"tool":"run_command","command":"ls -la"},"state":{"type":"success","output":"ok"},"timestamp":1794000040000},
	    {"id":"t2","type":"tool","name":"edit_file","input":{"tool":"edit_file","file_path":"pkg/x.go","old_string":"a","new_string":"b"},"state":{"type":"success","output":""},"timestamp":1794000050000},
	    {"id":"e1","type":"error","error":"No credits remain","timestamp":1794000060000}
	  ]
	}`)

	cfg := &Config{Machine: "m"}
	st := loadState("gitlab-duo", session)
	els, title, err := readDuoArchive(duoArchiveFile(session))
	if err != nil {
		t.Fatal(err)
	}
	evs := eventsFromArchive(cfg, st, session, "/work/proj", title, els)
	for i := range evs {
		evs[i] = enrich(cfg, evs[i], "gitlab-duo", "hook")
	}
	if len(evs) != 5 {
		t.Fatalf("want 5 events, got %d: %+v", len(evs), evs)
	}
	if evs[0].Type != "prompt" || evs[0].Title != "Poe poem to track" || evs[0].TS != 1794000000000 {
		t.Fatalf("prompt: %+v", evs[0])
	}
	if evs[1].Type != "turn_end" || evs[1].DurationMs != 30000 {
		t.Fatalf("turn: %+v", evs[1])
	}
	if evs[2].Type != "tool" || evs[2].Tool != "run_command" || evs[2].Command != "ls -la" {
		t.Fatalf("command tool: %+v", evs[2])
	}
	if evs[3].Type != "tool" || !evs[3].IsWrite || len(evs[3].Files) != 1 || evs[3].Files[0].Path != "/work/proj/pkg/x.go" {
		t.Fatalf("edit tool: %+v", evs[3])
	}
	if !evs[4].Error || evs[4].Type != "turn_end" {
		t.Fatalf("error event: %+v", evs[4])
	}
	// ids are deterministic
	if evs[0].ID == "" || evs[0].ID != duoEID(session, "prompt", "u1") {
		t.Fatalf("prompt id: %q", evs[0].ID)
	}
}

func TestDuoExportToEvents(t *testing.T) {
	testHome(t)
	session := "42"
	// cwd anchors <gl-duo-root> back to a real path.
	bundle := `{
	  "schemaVersion":"1.0","exportedAt":"2026-11-07T13:31:42.107Z",
	  "session":{"id":"42","title":"fix build","flow":"developer/v1"},
	  "workspace":{"rootName":"proj"},
	  "summary":{"entryCount":3,"toolExecutionCount":1,"userGoals":["fix build"],"filesRead":[],"filesChanged":["pkg/x.go"],"commandsRun":["go test"],"unresolvedErrors":[],"pendingToolCalls":[]},
	  "transcript":[
	    {"id":"user-0","timestamp":"2026-11-06T16:30:34.062440+00:00","type":"user","content":"fix the failing build"},
	    {"id":"tool-1","timestamp":"2026-11-06T16:30:50.000000+00:00","type":"tool","content":"ran","tool":{"name":"edit_file","args":{"file_path":"<gl-duo-root>/pkg/x.go","old_string":"a","new_string":"b"},"response":{"content":"ok"}}},
	    {"id":"agent-2","timestamp":"2026-11-06T16:31:04.000000+00:00","type":"agent","content":"done"}
	  ]
	}`
	b, err := parseDuoBundle([]byte(bundle))
	if err != nil {
		t.Fatal(err)
	}
	cfg := &Config{Machine: "m"}
	st := loadState("gitlab-duo", session)
	evs := eventsFromBundle(cfg, st, session, "/work/proj", b)
	for i := range evs {
		evs[i] = enrich(cfg, evs[i], "gitlab-duo", "hook")
	}
	if len(evs) != 3 {
		t.Fatalf("want 3 events, got %d: %+v", len(evs), evs)
	}
	if evs[0].Type != "prompt" || evs[0].Title != "fix build" {
		t.Fatalf("prompt: %+v", evs[0])
	}
	if evs[1].Type != "tool" || len(evs[1].Files) != 1 || evs[1].Files[0].Path != "/work/proj/pkg/x.go" {
		t.Fatalf("tool (root must be resolved): %+v", evs[1])
	}
	if evs[2].Type != "turn_end" || evs[2].DurationMs == 0 {
		t.Fatalf("turn: %+v", evs[2])
	}
}

func TestDuoToolHashMatchesLiveAndArchive(t *testing.T) {
	live := map[string]any{"tool": "run_command", "command": "ls -la"}
	archive := json.RawMessage(`{"command":"ls -la","tool":"run_command"}`)
	if toolHash("run_command", live) != toolHash("run_command", archive) {
		t.Fatal("live and archive tool inputs must hash the same")
	}
	if toolHash("Run_Command", live) != toolHash("run_command", live) {
		t.Fatal("tool names must be case-insensitive")
	}
}

func TestDuoArchiveDedupesLiveTools(t *testing.T) {
	home := testHome(t)
	session := "7"
	writeDuoArchive(t, home, session, `{
	  "version":1,"sessionId":"7","title":"","elements":[
	    {"id":"t1","type":"tool","name":"run_command","input":{"tool":"run_command","command":"ls -la"},"state":{"type":"success"},"timestamp":1794000040000}
	  ]
	}`)
	cfg := &Config{Machine: "m"}
	st := loadState("gitlab-duo", session)
	// Simulate the live PreToolUse hook having already counted this call.
	st.markSeen(toolHash("run_command", map[string]any{"tool": "run_command", "command": "ls -la"}))
	st.save("gitlab-duo", session)

	els, title, _ := readDuoArchive(duoArchiveFile(session))
	evs := eventsFromArchive(cfg, loadState("gitlab-duo", session), session, "/w", title, els)
	if len(evs) != 0 {
		t.Fatalf("live tool should be skipped, got %+v", evs)
	}
}

func TestDuoIntegrationIsHooksOnly(t *testing.T) {
	home := testHome(t)
	mustInstall(t, "gitlab-duo")

	hooks := read(t, filepath.Join(home, ".gitlab", "duo", "hooks.json"))
	for _, ev := range []string{"SessionStart", "PreToolUse", "SessionEnd"} {
		if !strings.Contains(hooks, ev) {
			t.Fatalf("hooks.json missing %s: %s", ev, hooks)
		}
	}
	if exists(filepath.Join(home, ".gitlab", "duo", "mcp.json")) {
		t.Fatal("connector must not install an MCP server")
	}
	if findIntegration("gitlab-duo").method != "hooks" {
		t.Fatal("gitlab-duo must be a hooks connector")
	}

	if _, err := findIntegration("gitlab-duo").uninstall(); err != nil {
		t.Fatal(err)
	}
	if exists(filepath.Join(home, ".gitlab", "duo", "hooks.json")) && strings.Contains(read(t, filepath.Join(home, ".gitlab", "duo", "hooks.json")), "vibetime") {
		t.Fatal("uninstall left our hooks behind")
	}
}

func TestDuoTitleSkipsSynthetic(t *testing.T) {
	st := &sessState{}
	if got := duoTitle(st, "", "<<<DUO_CONTINUED_CONTEXT>>>"); got != "" || st.Titled {
		t.Fatalf("synthetic marker must not title the session: %q", got)
	}
	if got := duoTitle(st, "Real title", "whatever"); got != "Real title" || !st.Titled {
		t.Fatalf("real title: %q", got)
	}
	st2 := &sessState{}
	if got := duoTitle(st2, "", "fix the failing build\nmore"); got != "fix the failing build more" {
		t.Fatalf("prompt title: %q", got)
	}
}

func TestDuoWatchOnceCountsThenIdempotent(t *testing.T) {
	home := testHome(t)
	session := "s-watch"
	writeDuoArchive(t, home, session, `{
	  "version":1,"sessionId":"s-watch","title":"live","elements":[
	    {"id":"u1","type":"message","role":"user","content":"hi","timestamp":1794000000000},
	    {"id":"a1","type":"message","role":"assistant","content":"yo","timestamp":1794000020000}
	  ]
	}`)
	cfg := &Config{Machine: "m"}
	n, err := duoWatchOnce(cfg, session, "/w")
	if err != nil {
		t.Fatal(err)
	}
	if n != 2 {
		t.Fatalf("first pass: want 2 events, got %d", n)
	}
	n, err = duoWatchOnce(cfg, session, "/w")
	if err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Fatalf("second pass must be a no-op, got %d", n)
	}
}

func TestDuoWatchIgnoresMissingArchive(t *testing.T) {
	testHome(t)
	n, err := duoWatchOnce(&Config{Machine: "m"}, "nope", "/w")
	if err != nil || n != 0 {
		t.Fatalf("missing archive: n=%d err=%v", n, err)
	}
}

func TestDuoArchiveLookup(t *testing.T) {
	home := testHome(t)
	writeDuoArchive(t, home, "123", `{"version":1,"sessionId":"123","elements":[]}`)
	if got := duoArchiveFile("123"); got == "" {
		t.Fatal("archive not found")
	}
	if duoArchiveFile("nope") != "" {
		t.Fatal("unexpected archive match")
	}
}
