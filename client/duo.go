package main

import (
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"
)

// GitLab Duo connector: rich session data, no MCP.
//
// Duo's hooks are thin (SessionStart / PreToolUse / SessionEnd carry no prompt
// text, tool results or errors) and it keeps no live transcript. Both the stock
// CLI and builds that keep a local archive can still hand over the whole
// conversation at SessionEnd:
//
//   - the local session archive a patched build writes to
//     ~/.config/gitlab/duo/sessions/<host>/<id>.json, when present;
//   - otherwise `duo export --existing-session-id <id> --output-format json`,
//     which works on the stock CLI (it reads the session from GitLab).
//
// Either source is turned into ordinary vibetime events (prompt / tool /
// turn_end) with the original timestamps, so prompts, tool files, commands and
// turn durations all reach the server. The work runs detached so shutting Duo
// down is never blocked.

// ---------------------------------------------------------------- archive

type duoElement struct {
	ID      string          `json:"id"`
	Type    string          `json:"type"` // message | tool | error | info
	Role    string          `json:"role"`
	Content string          `json:"content"`
	Name    string          `json:"name"`
	Input   json.RawMessage `json:"input"`
	State   struct {
		Type string `json:"type"`
	} `json:"state"`
	Timestamp int64 `json:"timestamp"` // epoch ms
}

type duoArchive struct {
	Title    string       `json:"title"`
	Elements []duoElement `json:"elements"`
}

// ---------------------------------------------------------------- export bundle

type duoToolCall struct {
	Name     string         `json:"name"`
	Args     map[string]any `json:"args"`
	Response struct {
		Status string `json:"status"`
	} `json:"response"`
}

type duoEntry struct {
	ID        string       `json:"id"`
	Timestamp string       `json:"timestamp"`
	Type      string       `json:"type"` // user | agent | tool | request
	Content   string       `json:"content"`
	Tool      *duoToolCall `json:"tool"`
}

type duoBundle struct {
	SchemaVersion string `json:"schemaVersion"`
	Session       struct {
		Title string `json:"title"`
	} `json:"session"`
	Transcript []duoEntry `json:"transcript"`
}

// ---------------------------------------------------------------- keys / ids

// toolHash keys a tool call by name + input, so the live PreToolUse event and
// the transcript record of the same call collapse into one. Go marshals map
// keys sorted, so the two spellings of an input hash identically.
func toolHash(name string, input any) string {
	b, _ := json.Marshal(asMap(input))
	h := sha1.Sum([]byte(strings.ToLower(name) + "\x00" + string(b)))
	return "t:" + hex.EncodeToString(h[:10])
}

// duoEID is a deterministic event id: re-ingesting a session (or the SessionEnd
// hook firing twice) produces the same id, which the server drops as a dup.
func duoEID(session, tag, key string) string {
	h := sha1.Sum([]byte("duo\x00" + session + "\x00" + tag + "\x00" + key))
	return "duo-" + hex.EncodeToString(h[:12])
}

// ---------------------------------------------------------------- command

func cmdDuoIngest(args []string) error {
	fs := flag.NewFlagSet("duo-ingest", flag.ExitOnError)
	session := fs.String("session", "", "Duo session id")
	cwd := fs.String("cwd", "", "session working directory")
	source := fs.String("source", "auto", "auto | archive | export")
	duoBin := fs.String("duo", "", "path to the duo binary (default: $VIBETIME_DUO_BIN or PATH)")
	dry := fs.Bool("dry-run", false, "print events as JSONL instead of queueing them")
	_ = fs.Parse(args)

	cfg := loadConfig()

	// Standalone use (`vibetime ingest-duo`) may pipe the hook payload on stdin.
	if *session == "" {
		if p := duoStdinPayload(); p != nil {
			*session = str(p, "session_id", "sessionId")
			if *cwd == "" {
				*cwd = str(p, "cwd")
			}
		}
	}
	if *session == "" {
		return errors.New("duo-ingest: --session (or a hook payload on stdin) is required")
	}

	st := loadState("gitlab-duo", *session)
	if *cwd == "" {
		*cwd = st.Cwd
	} else {
		st.Cwd = *cwd
	}

	var evs []Event
	used := ""
	if *source == "auto" || *source == "archive" {
		if f := duoArchiveFile(*session); f != "" {
			els, title, err := readDuoArchive(f)
			if err != nil {
				logError("duo-ingest: archive " + f + ": " + err.Error())
			} else {
				evs = eventsFromArchive(cfg, st, *session, *cwd, title, els)
				used = "archive"
			}
		} else if *source == "archive" {
			return errors.New("duo-ingest: no local session archive for " + *session)
		}
	}
	if len(evs) == 0 && (*source == "auto" || *source == "export") {
		bin := duoBinary(*duoBin)
		if bin == "" {
			if *source == "export" {
				return errors.New("duo-ingest: duo not found on PATH")
			}
			logError("duo-ingest: duo not found and no local archive for " + *session)
			return nil
		}
		out, err := duoExport(bin, *session, *cwd)
		if err != nil {
			// The session may belong to another account or be gone; nothing to do.
			logError("duo-ingest: " + err.Error())
			return nil
		}
		b, err := parseDuoBundle(out)
		if err != nil {
			logError("duo-ingest: bad export for " + *session + ": " + err.Error())
			return nil
		}
		evs = eventsFromBundle(cfg, st, *session, *cwd, b)
		used = "export"
	}
	if len(evs) == 0 {
		return nil
	}
	if !*dry {
		st.save("gitlab-duo", *session)
	}

	for i := range evs {
		evs[i] = enrich(cfg, evs[i], "gitlab-duo", "hook")
	}
	if *dry {
		for _, e := range evs {
			b, _ := json.Marshal(e)
			fmt.Println(string(b))
		}
		return nil
	}
	if err := enqueue(cfg, evs); err != nil {
		return err
	}
	logError(fmt.Sprintf("duo-ingest: session %s via %s: %d event(s)", *session, used, len(evs)))
	maybeSpawnFlush(true)
	return nil
}

// duoStdinPayload reads one JSON object from stdin if it looks like a hook
// payload; used when the command is invoked without --session.
func duoStdinPayload() map[string]any {
	if fi, err := os.Stdin.Stat(); err != nil || fi.Mode()&os.ModeCharDevice != 0 {
		return nil
	}
	b, _ := io.ReadAll(io.LimitReader(os.Stdin, 1<<20))
	b = bytes.TrimSpace(b)
	if len(b) == 0 || b[0] != '{' {
		return nil
	}
	var p map[string]any
	if json.Unmarshal(b, &p) != nil {
		return nil
	}
	return p
}

// ---------------------------------------------------------------- sources

// duoArchiveFile finds <id>.json in the patched build's local session archive,
// across every GitLab host and XDG location.
func duoArchiveFile(session string) string {
	if session == "" {
		return ""
	}
	var roots []string
	if x := os.Getenv("XDG_CONFIG_HOME"); x != "" {
		roots = append(roots, filepath.Join(x, "gitlab", "duo", "sessions"))
	}
	roots = append(roots, filepath.Join(homeDir(), ".config", "gitlab", "duo", "sessions"))
	name := session + ".json"
	for _, root := range roots {
		if m, _ := filepath.Glob(filepath.Join(root, "*", name)); len(m) > 0 {
			return m[0]
		}
		if p := filepath.Join(root, name); exists(p) {
			return p
		}
	}
	return ""
}

func readDuoArchive(path string) ([]duoElement, string, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, "", err
	}
	var a duoArchive
	if err := json.Unmarshal(b, &a); err != nil {
		return nil, "", err
	}
	return a.Elements, a.Title, nil
}

// duoBinary resolves the Duo CLI: explicit flag, then $VIBETIME_DUO_BIN, then
// PATH, then the per-user install the setup puts on PATH.
func duoBinary(flagVal string) string {
	for _, c := range []string{flagVal, os.Getenv("VIBETIME_DUO_BIN")} {
		if c != "" && exists(c) {
			return c
		}
	}
	if p, err := exec.LookPath("duo"); err == nil {
		return p
	}
	for _, p := range []string{h(".local", "bin", "duo"), "/usr/local/bin/duo", "/usr/bin/duo"} {
		if exists(p) {
			return p
		}
	}
	return ""
}

// duoExport runs `duo export` and returns the JSON bundle.
func duoExport(bin, session, cwd string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, bin, "export", "--existing-session-id", session, "--output-format", "json")
	if cwd != "" && isDir(cwd) {
		cmd.Dir = cwd
	}
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	cmd.WaitDelay = 2 * time.Second
	if err := cmd.Run(); err != nil {
		if ctx.Err() == context.DeadlineExceeded {
			return nil, fmt.Errorf("duo export %s: timed out", session)
		}
		return nil, fmt.Errorf("duo export %s: %v: %s", session, err, truncate(errb.String(), 200))
	}
	if out.Len() == 0 {
		return nil, fmt.Errorf("duo export %s: empty output", session)
	}
	return out.Bytes(), nil
}

func parseDuoBundle(b []byte) (*duoBundle, error) {
	var out duoBundle
	if err := json.Unmarshal(bytes.TrimSpace(b), &out); err != nil {
		return nil, err
	}
	if out.SchemaVersion == "" && len(out.Transcript) == 0 {
		return nil, errors.New("not a session export bundle")
	}
	return &out, nil
}

// resolveRoot undoes the export's `<gl-duo-root>` anchoring with the real cwd,
// so file paths (and therefore projects and languages) survive.
func resolveRoot(v any, root string) any {
	if root == "" {
		return v
	}
	switch t := v.(type) {
	case string:
		return strings.ReplaceAll(t, "<gl-duo-root>", root)
	case map[string]any:
		for k, x := range t {
			t[k] = resolveRoot(x, root)
		}
	case []any:
		for i, x := range t {
			t[i] = resolveRoot(x, root)
		}
	}
	return v
}

// Both Duo feeds use the same stable IDs, de-duplication and turn boundaries.
// Keep the transport-specific field mapping in the two adapters below.
type duoEvents struct {
	state     *sessState
	base      Event
	title     string
	turnStart int64
	events    []Event
}

func newDuoEvents(cfg *Config, st *sessState, session, cwd, title string) *duoEvents {
	return &duoEvents{
		state: st, title: title,
		base: Event{Agent: "gitlab-duo", Integration: "hook", Session: session,
			Cwd: cwd, Machine: cfg.machine(), AgentVersion: st.Version},
	}
}

func (d *duoEvents) message(ts int64, id, role, text string) {
	e := d.base
	if ts == 0 {
		ts = nowMs()
	}
	e.TS = ts
	switch role {
	case "user":
		if d.state.seen("p:" + id) {
			return
		}
		d.state.markSeen("p:" + id)
		e.ID = duoEID(e.Session, "prompt", id)
		e.Type, e.Title = "prompt", duoTitle(d.state, d.title, text)
		d.turnStart = ts
	case "agent":
		if d.state.seen("a:" + id) {
			return
		}
		d.state.markSeen("a:" + id)
		e.ID = duoEID(e.Session, "agent", id)
		e.Type = "turn_end"
		if delta := ts - d.turnStart; d.turnStart > 0 && delta > 0 && delta < (6*time.Hour).Milliseconds() {
			e.DurationMs = delta
		}
		d.turnStart = 0
	case "error":
		if d.state.seen("e:" + id) {
			return
		}
		d.state.markSeen("e:" + id)
		e.ID = duoEID(e.Session, "error", id)
		e.Type, e.Error = "turn_end", true
		d.turnStart = 0
	default:
		return
	}
	d.events = append(d.events, e)
}

func (d *duoEvents) tool(ts int64, name string, input any, failed bool) {
	h := toolHash(name, input)
	if d.state.seen(h) {
		return
	}
	d.state.markSeen(h)
	e := d.base
	if ts == 0 {
		ts = nowMs()
	}
	e.TS, e.ID = ts, duoEID(e.Session, "tool", h)
	e.Type, e.Tool, e.Error = "tool", name, failed
	if raw, ok := input.(json.RawMessage); ok {
		e.ToolInput = raw
	} else {
		e.ToolInput, _ = json.Marshal(input)
	}
	d.events = append(d.events, e)
}

func eventsFromArchive(cfg *Config, st *sessState, session, cwd, title string, els []duoElement) []Event {
	d := newDuoEvents(cfg, st, session, cwd, title)
	for _, el := range els {
		switch el.Type {
		case "message":
			switch el.Role {
			case "user":
				d.message(el.Timestamp, el.ID, "user", el.Content)
			case "assistant":
				d.message(el.Timestamp, el.ID, "agent", "")
			}
		case "tool":
			d.tool(el.Timestamp, el.Name, el.Input, el.State.Type == "error")
		case "error":
			d.message(el.Timestamp, el.ID, "error", "")
		}
	}
	return d.events
}

func eventsFromBundle(cfg *Config, st *sessState, session, cwd string, b *duoBundle) []Event {
	if cwd == "" {
		cwd = st.Cwd
	}
	d := newDuoEvents(cfg, st, session, cwd, b.Session.Title)
	for _, en := range b.Transcript {
		switch en.Type {
		case "user", "agent":
			d.message(parseTS(en.Timestamp), en.ID, en.Type, en.Content)
		case "tool":
			if tool := en.Tool; tool != nil {
				resolveRoot(tool.Args, cwd)
				d.tool(parseTS(en.Timestamp), tool.Name, tool.Args, strings.EqualFold(tool.Response.Status, "error"))
			}
		}
	}
	return d.events
}

// duoTitle picks a session title once: the archive/export title when present,
// otherwise the first line of the first real prompt. Synthetic continuation
// markers are skipped so a later prompt can supply the title.
func duoTitle(st *sessState, title, firstPrompt string) string {
	if st.Titled {
		return ""
	}
	t := strings.TrimSpace(title)
	if i := strings.IndexByte(t, '\n'); i >= 0 {
		t = strings.TrimSpace(t[:i])
	}
	if t == "" || titleLooksSynthetic(t) {
		t = titleFromPrompt(firstPrompt)
	}
	if t == "" || titleLooksSynthetic(t) {
		return ""
	}
	st.Titled = true
	return truncate(t, 120)
}

// titleLooksSynthetic drops Duo's internal hand-off markers, which would
// otherwise become a session title on a restored / continued chat.
func titleLooksSynthetic(s string) bool {
	if strings.HasPrefix(s, "<<<") || strings.HasPrefix(s, "---") {
		return true
	}
	u := strings.ToUpper(s)
	return strings.Contains(u, "DUO_CONTINUED_CONTEXT") || strings.Contains(u, "DUO CONTINUED CONTEXT")
}

// ---------------------------------------------------------------- live watcher

// Duo's only live hook is SessionStart: PreToolUse is part of the tool-approval
// flow and never runs under `--dangerously-skip-permissions` (or headless), and
// prompts/turns have no hook at all. A running session therefore looks idle
// until it ends and the transcript is read back. A patched build, however,
// rewrites its archive live (atomically, after every turn), so `duo-watch` tails
// that file and feeds the events as they appear — near-real-time counting, and
// purely best-effort on the stock CLI (no archive -> no-op, SessionEnd covers it).

func duoShort(session string) string {
	h := sha1.Sum([]byte(session))
	return hex.EncodeToString(h[:6])
}

// duoDoneMarker is set at SessionEnd so the live watcher stops without racing
// the detached final ingest.
func duoDoneMarker(session string) string {
	return vtPath("state", "gitlab-duo-"+duoShort(session)+".done")
}

func fileSig(p string) string {
	st, err := os.Stat(p)
	if err != nil {
		return ""
	}
	return fmt.Sprintf("%d:%d", st.Size(), st.ModTime().UnixNano())
}

func pidAlive(pid int) bool {
	if pid <= 1 {
		return false
	}
	if runtime.GOOS == "linux" {
		_, err := os.Stat(fmt.Sprintf("/proc/%d", pid))
		return err == nil
	}
	return exec.Command("ps", "-p", strconv.Itoa(pid)).Run() == nil
}

// duoWatchOnce reads the live archive and queues the events not counted yet.
func duoWatchOnce(cfg *Config, session, cwd string) (int, error) {
	f := duoArchiveFile(session)
	if f == "" {
		return 0, nil
	}
	st := loadState("gitlab-duo", session)
	if cwd == "" {
		cwd = st.Cwd
	} else {
		st.Cwd = cwd
	}
	els, title, err := readDuoArchive(f)
	if err != nil {
		return 0, err
	}
	evs := eventsFromArchive(cfg, st, session, cwd, title, els)
	if len(evs) == 0 {
		return 0, nil
	}
	for i := range evs {
		evs[i] = enrich(cfg, evs[i], "gitlab-duo", "hook")
	}
	if err := enqueue(cfg, evs); err != nil {
		return 0, err
	}
	st.save("gitlab-duo", session)
	return len(evs), nil
}

// cmdDuoWatch polls a session's archive until the Duo process exits (or the
// session ends), queueing whatever turns have completed in the meantime.
func cmdDuoWatch(args []string) error {
	fs := flag.NewFlagSet("duo-watch", flag.ExitOnError)
	session := fs.String("session", "", "Duo session id")
	cwd := fs.String("cwd", "", "session working directory")
	agentPID := fs.Int("watch-pid", 0, "exit once this process (the Duo CLI) is gone")
	interval := fs.Duration("interval", 15*time.Second, "how often to look at the archive")
	idle := fs.Duration("idle", 3*time.Minute, "give up when no archive ever shows up")
	maxd := fs.Duration("max", 12*time.Hour, "hard runtime cap")
	_ = fs.Parse(args)
	if *session == "" {
		return errors.New("duo-watch: --session is required")
	}

	lock := "duo-watch-" + duoShort(*session) + ".lock"
	rel, ok := acquireLock(lock)
	if !ok {
		return nil // another watcher already owns this session
	}
	defer rel()
	lockPath := vtPath(lock)
	marker := duoDoneMarker(*session)

	cfg := loadConfig()
	start := time.Now()
	sawArchive := false
	lastSig := ""
	for {
		if exists(marker) {
			return nil // SessionEnd ran; it does the final ingest itself
		}
		if *agentPID > 1 && !pidAlive(*agentPID) {
			if _, err := duoWatchOnce(cfg, *session, *cwd); err == nil {
				maybeSpawnFlush(false)
			}
			return nil
		}
		if f := duoArchiveFile(*session); f != "" {
			sawArchive = true
			if sig := fileSig(f); sig != lastSig {
				lastSig = sig
				if n, err := duoWatchOnce(cfg, *session, *cwd); err != nil {
					logError("duo-watch: " + err.Error())
				} else if n > 0 {
					maybeSpawnFlush(false)
				}
			}
		}
		if !sawArchive && time.Since(start) > *idle {
			return nil // stock Duo: no archive, the SessionEnd export covers it
		}
		if time.Since(start) > *maxd {
			return nil
		}
		now := time.Now()
		_ = os.Chtimes(lockPath, now, now) // keep the lock from going stale
		time.Sleep(*interval)
	}
}

// spawnDuoWatch starts `vibetime duo-watch` detached. It is a no-op if the
// archive never appears, so stock Duo is unaffected.
func spawnDuoWatch(session, cwd string, agentPID int) {
	if session == "" {
		return
	}
	_ = os.Remove(duoDoneMarker(session)) // a fresh session clears the stop flag
	args := []string{"duo-watch", "--session", session}
	if cwd != "" {
		args = append(args, "--cwd", cwd)
	}
	if agentPID > 1 {
		args = append(args, "--watch-pid", strconv.Itoa(agentPID))
	}
	spawnDetached(args...)
}

// ---------------------------------------------------------------- detached spawn

// spawnDuoIngest starts `vibetime duo-ingest` in its own session so the Duo
// process can exit immediately; the export (network) happens afterwards.
func spawnDuoIngest(session, cwd string) {
	if session == "" {
		return
	}
	args := []string{"duo-ingest", "--session", session}
	if cwd != "" {
		args = append(args, "--cwd", cwd)
	}
	spawnDetached(args...)
}
