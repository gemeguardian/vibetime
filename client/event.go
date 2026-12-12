package main

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

// Event is the wire format of POST /api/v1/events.
type Event struct {
	ID            string    `json:"id"`
	TS            int64     `json:"ts"` // unix ms
	Agent         string    `json:"agent"`
	AgentVersion  string    `json:"agent_version,omitempty"`
	Integration   string    `json:"integration,omitempty"` // hook | plugin | mcp | cli
	Session       string    `json:"session,omitempty"`
	ParentSession string    `json:"parent_session,omitempty"`
	Type          string    `json:"type"` // session_start prompt tool file usage turn_end session_end activity
	Cwd           string    `json:"cwd,omitempty"`
	Project       string    `json:"project,omitempty"` // project root path (or "server")
	Branch        string    `json:"branch,omitempty"`
	Files         []FileRef `json:"files,omitempty"`
	IsWrite       bool      `json:"is_write,omitempty"`
	LinesAdded    int       `json:"lines_added,omitempty"`
	LinesRemoved  int       `json:"lines_removed,omitempty"`
	Tool          string    `json:"tool,omitempty"`
	Command       string    `json:"command,omitempty"` // first 200 chars, only for language hints
	Model         string    `json:"model,omitempty"`
	DurationMs    int64     `json:"duration_ms,omitempty"`
	Tokens        *Tokens   `json:"tokens,omitempty"`
	Title         string    `json:"title,omitempty"`
	Error         bool      `json:"error,omitempty"`
	Machine       string    `json:"machine,omitempty"`

	// Raw tool input, only accepted from local plugins (`vibetime ingest`); turned into
	// files/project/lines by the client and never sent to the server.
	ToolInput json.RawMessage `json:"tool_input,omitempty"`
}

type FileRef struct {
	Path    string `json:"path"`
	Project string `json:"project,omitempty"`
}

type Tokens struct {
	Input      int64 `json:"input,omitempty"`
	Output     int64 `json:"output,omitempty"`
	Reasoning  int64 `json:"reasoning,omitempty"`
	CacheRead  int64 `json:"cache_read,omitempty"`
	CacheWrite int64 `json:"cache_write,omitempty"`
}

func (t *Tokens) add(o *Tokens) {
	if o == nil {
		return
	}
	t.Input += o.Input
	t.Output += o.Output
	t.Reasoning += o.Reasoning
	t.CacheRead += o.CacheRead
	t.CacheWrite += o.CacheWrite
}

func (t *Tokens) empty() bool {
	return t == nil || t.Input+t.Output+t.Reasoning+t.CacheRead+t.CacheWrite == 0
}

func newID() string {
	b := make([]byte, 12)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func truncate(s string, n int) string {
	s = strings.TrimSpace(s)
	for i := range s {
		if n == 0 {
			// A short title must not retain the entire input (potentially a large prompt).
			return strings.Clone(s[:i])
		}
		n--
	}
	return s
}

// ---------------------------------------------------------------- queue

// enqueue writes bounded files in ~/.vibetime/queue (atomic rename, no locks needed).
// Leave room for the final event and the client envelope under the server's 32 MiB cap.
const maxBatchBytes = 24 << 20

func enqueue(cfg *Config, evs []Event) error {
	if len(evs) == 0 {
		return nil
	}
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	for i := range evs {
		e := &evs[i]
		if e.ID == "" {
			e.ID = newID()
		}
		if e.TS == 0 {
			e.TS = nowMs()
		}
		e.ToolInput = nil
		if cfg.HideFileNames {
			for j := range e.Files {
				e.Files[j].Path = hideName(e.Files[j].Path)
			}
		}
		if cfg.NoCommands {
			e.Command = ""
		}
		if cfg.NoTitles {
			e.Title = ""
		}
		if err := enc.Encode(e); err != nil {
			return err
		}
		if (i+1)%maxBatch == 0 || buf.Len() >= maxBatchBytes || i == len(evs)-1 {
			if err := writeQueueFile(buf.Bytes()); err != nil {
				return err
			}
			buf.Reset()
		}
	}
	return nil
}

func writeQueueFile(data []byte) error {
	dir := vtPath("queue")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	name := fmt.Sprintf("%d-%d-%s", time.Now().UnixNano(), os.Getpid(), newID()[:6])
	tmp := filepath.Join(dir, name+".tmp")
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, filepath.Join(dir, name+".jsonl"))
}

func hideName(p string) string {
	ext := filepath.Ext(p)
	base := strings.ToLower(filepath.Base(p))
	if ext == "" {
		// keep well-known extension-less names (Dockerfile, Makefile) for language detection
		switch base {
		case "dockerfile", "makefile", "gemfile", "rakefile", "justfile", "cmakelists.txt":
			return base
		}
		return "file"
	}
	return "file" + ext
}

func queueFiles() []string {
	dir := vtPath("queue")
	// ReadDir returns sorted names, including when the directory contains glob characters.
	entries, _ := os.ReadDir(dir)
	files := make([]string, 0, len(entries))
	for _, entry := range entries {
		if !entry.IsDir() && strings.HasSuffix(entry.Name(), ".jsonl") {
			files = append(files, filepath.Join(dir, entry.Name()))
		}
	}
	return files
}

// ---------------------------------------------------------------- flushing

const lockStale = 3 * time.Minute

func acquireLock(name string) (release func(), ok bool) {
	p := vtPath(name)
	_ = os.MkdirAll(vtDir(), 0o700)
	for attempt := 0; attempt < 2; attempt++ {
		f, err := os.OpenFile(p, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
		if err == nil {
			fmt.Fprintf(f, "%d", os.Getpid())
			f.Close()
			return func() { os.Remove(p) }, true
		}
		if st, e := os.Stat(p); e == nil && time.Since(st.ModTime()) > lockStale {
			os.Remove(p)
			continue
		}
		return nil, false
	}
	return nil, false
}

func lockHeld(name string) bool {
	st, err := os.Stat(vtPath(name))
	return err == nil && time.Since(st.ModTime()) < lockStale
}

// maybeSpawnFlush starts a detached `vibetime flush` unless one is running or the
// server failed recently (then the queue simply waits for the next attempt).
func maybeSpawnFlush(urgent bool) {
	if lockHeld("flush.lock") || lockHeld("flush.pending") {
		return
	}
	if !urgent {
		if st, err := os.Stat(vtPath("last_error")); err == nil && time.Since(st.ModTime()) < 60*time.Second {
			return
		}
	}
	spawnDetached("flush")
}

// Called by hooks and Duo: do not keep the host's stdio open in the worker.
func spawnDetached(args ...string) {
	exe, err := os.Executable()
	if err != nil {
		return
	}
	cmd := exec.Command(exe, args...)
	detach(cmd)
	if err := cmd.Start(); err == nil {
		_ = cmd.Process.Release()
	}
}

func cmdFlush(args []string) error {
	fs := flag.NewFlagSet("flush", flag.ExitOnError)
	now := fs.Bool("now", false, "do not wait for more events")
	_ = fs.Parse(args)
	if !*now {
		// Coalesce simultaneous hooks, but let an explicit --now or stats flush immediately.
		release, ok := acquireLock("flush.pending")
		if !ok {
			return nil
		}
		defer release()
		time.Sleep(1500 * time.Millisecond)
	}
	n, err := flush(loadConfig())
	if *now {
		if err != nil {
			return err
		}
		fmt.Printf("sent %d events\n", n)
	}
	return nil
}

const maxBatch = 2000

// flush sends every queued event. Safe to call concurrently (lock file).
func flush(cfg *Config) (int, error) {
	release, ok := acquireLock("flush.lock")
	if !ok {
		return 0, nil
	}
	defer release()
	if cfg.ServerURL == "" || cfg.APIKey == "" {
		return 0, errors.New("not configured: run `vibetime setup`")
	}
	sent := 0
	scratch := make([]byte, 4096)
	for round := 0; round < 50; round++ {
		files := queueFiles()
		if len(files) == 0 {
			break
		}
		var batch []json.RawMessage
		var readErr error
		size := 0
		used := files[:0]
		for _, f := range files {
			start, prevSize := len(batch), size
			if err := scanQueueFile(f, scratch, func(line []byte) {
				batch = append(batch, bytes.Clone(line))
				size += len(line) + 1
			}); err != nil {
				// Keep the entire unreadable file queued, without blocking other files.
				batch, size, readErr = batch[:start], prevSize, err
				continue
			}
			if start > 0 && (len(batch) > maxBatch || size > maxBatchBytes) {
				batch = batch[:start]
				break
			}
			used = append(used, f)
			if len(batch) >= maxBatch {
				break
			}
		}
		if len(used) == 0 && readErr != nil {
			markError("reading queue: " + readErr.Error())
			return sent, readErr
		}
		if len(batch) == 0 {
			for _, f := range used {
				os.Remove(f)
			}
			continue
		}
		status, body, err := postEvents(cfg, batch)
		switch {
		case err != nil:
			markError("sending events: " + err.Error())
			return sent, err
		case status >= 200 && status < 300:
			for _, f := range used {
				os.Remove(f)
			}
			sent += len(batch)
			os.Remove(vtPath("last_error"))
			_ = os.WriteFile(vtPath("last_flush"), []byte(time.Now().Format(time.RFC3339)), 0o600)
		case status == 400 || status == 413 || status == 422:
			// the server will never accept these: park them for inspection
			_ = os.MkdirAll(vtPath("rejected"), 0o700)
			for _, f := range used {
				_ = os.Rename(f, filepath.Join(vtPath("rejected"), filepath.Base(f)))
			}
			markError(fmt.Sprintf("server rejected %d events (%d): %s", len(batch), status, truncate(body, 300)))
		case status == 401 || status == 403:
			// keep the events queued: they are sent once the machine signs in again
			markError(fmt.Sprintf("token rejected (%d): run `vibetime login`", status))
			return sent, fmt.Errorf("token rejected (%d): run `vibetime login`", status)
		default:
			markError(fmt.Sprintf("server error %d: %s", status, truncate(body, 300)))
			return sent, fmt.Errorf("server returned %d: %s", status, truncate(body, 200))
		}
	}
	pruneQueue()
	return sent, nil
}

func markError(msg string) {
	_ = os.WriteFile(vtPath("last_error"), []byte(time.Now().Format(time.RFC3339)+" "+msg), 0o600)
	logError(msg)
}

// scanQueueFile shares a scratch buffer across files. The visitor must copy any data
// it keeps beyond this call. Counting queued events never needs a copy.
func scanQueueFile(path string, scratch []byte, visit func([]byte)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	sc.Buffer(scratch, 4<<20)
	for sc.Scan() {
		if line := bytes.TrimSpace(sc.Bytes()); len(line) > 0 && json.Valid(line) {
			visit(line)
		}
	}
	return sc.Err()
}

func queuedEvents() int {
	n := 0
	scratch := make([]byte, 4096)
	for _, f := range queueFiles() {
		_ = scanQueueFile(f, scratch, func([]byte) { n++ })
	}
	return n
}

// pruneQueue keeps the offline queue bounded (30 days / 50 MB) and old state small.
func pruneQueue() {
	files := queueFiles()
	var total int64
	cutoff := time.Now().Add(-30 * 24 * time.Hour)
	for i := len(files) - 1; i >= 0; i-- {
		st, err := os.Stat(files[i])
		if err != nil {
			continue
		}
		total += st.Size()
		if total > 50<<20 || st.ModTime().Before(cutoff) {
			os.Remove(files[i])
		}
	}
	states, _ := filepath.Glob(filepath.Join(vtPath("state"), "*.json"))
	for _, s := range states {
		if st, err := os.Stat(s); err == nil && time.Since(st.ModTime()) > 14*24*time.Hour {
			os.Remove(s)
		}
	}
	tmps, _ := filepath.Glob(filepath.Join(vtPath("queue"), "*.tmp"))
	for _, t := range tmps {
		if st, err := os.Stat(t); err == nil && time.Since(st.ModTime()) > time.Hour {
			os.Remove(t)
		}
	}
}

var httpClient = &http.Client{Timeout: 20 * time.Second}

func userAgent() string {
	return fmt.Sprintf("vibetime/%s (%s; %s)", Version, runtime.GOOS, runtime.GOARCH)
}

// Cache only a capability returned by a successful ping. A separate marker lets
// background workers forget stale support without rewriting the user's config.
func (c *Config) setEventGzip(enabled bool) {
	path := vtPath("event-gzip")
	if enabled {
		if current, err := os.ReadFile(path); err == nil && string(current) == c.ServerURL {
			return
		}
		if os.MkdirAll(vtDir(), 0o700) == nil {
			_ = writeFileAtomic(path, []byte(c.ServerURL), 0o600)
		}
	} else {
		_ = os.Remove(path)
	}
}

func (c *Config) encodeEvents(data []byte) ([]byte, bool) {
	if len(data) < 4<<10 {
		return data, false
	}
	server, err := os.ReadFile(vtPath("event-gzip"))
	if err != nil || string(server) != c.ServerURL {
		return data, false
	}
	var buf bytes.Buffer
	z, _ := gzip.NewWriterLevel(&buf, gzip.BestSpeed)
	_, _ = z.Write(data)
	if z.Close() != nil || buf.Len() >= len(data) {
		return data, false
	}
	return buf.Bytes(), true
}

func postEvents(cfg *Config, batch []json.RawMessage) (int, string, error) {
	payload := map[string]any{
		"client": map[string]string{
			"version": Version, "os": runtime.GOOS, "arch": runtime.GOARCH, "machine": cfg.machine(),
		},
		"events": batch,
	}
	b, err := json.Marshal(payload)
	if err != nil {
		return 0, "", err
	}
	b, compressed := cfg.encodeEvents(b)
	req, err := http.NewRequest("POST", cfg.ServerURL+"/api/v1/events", bytes.NewReader(b))
	if err != nil {
		return 0, "", err
	}
	if compressed {
		req.Header.Set("Content-Encoding", "gzip")
	}
	req.Header.Set("Authorization", "Bearer "+cfg.APIKey)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", userAgent())
	resp, err := httpClient.Do(req)
	if err != nil {
		return 0, "", err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
	if compressed && (resp.StatusCode == 400 || resp.StatusCode == 415 || resp.StatusCode == 422) {
		// A proxy or a downgraded server may no longer accept gzip. Don't replay
		// the POST here or park the batch: leave it queued for the next plain flush.
		cfg.setEventGzip(false)
		return resp.StatusCode, "", fmt.Errorf("server rejected gzip (%d); next flush will use JSON", resp.StatusCode)
	}
	return resp.StatusCode, string(body), nil
}

// apiGet performs an authenticated GET against the server and decodes JSON into out.
// errUnauthorized: the server does not accept this machine's token (revoked, or the old server key).
var errUnauthorized = errors.New("token rejected (401): run `vibetime login`")

func apiGet(cfg *Config, path string, out any) error {
	if cfg.ServerURL == "" {
		return errors.New("not configured: run `vibetime setup`")
	}
	req, err := http.NewRequest("GET", cfg.ServerURL+path, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+cfg.APIKey)
	req.Header.Set("User-Agent", userAgent())
	resp, err := httpClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if resp.StatusCode == 401 {
		return errUnauthorized
	}
	if resp.StatusCode >= 300 {
		return fmt.Errorf("server returned %d: %s", resp.StatusCode, truncate(string(body), 200))
	}
	if out == nil {
		return nil
	}
	return json.Unmarshal(body, out)
}
