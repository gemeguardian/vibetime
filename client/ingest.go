package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
)

// cmdIngest reads JSONL events from stdin (used by the OpenCode plugin) and
// enriches them like hook events: tool_input -> files, project, branch, line counts.
func cmdIngest(args []string) error {
	fs := flag.NewFlagSet("ingest", flag.ExitOnError)
	agent := fs.String("agent", "", "default agent id")
	integration := fs.String("integration", "plugin", "integration kind")
	_ = fs.Parse(args)
	cfg := loadConfig()
	var evs []Event
	urgent := false
	sc := bufio.NewScanner(os.Stdin)
	sc.Buffer(make([]byte, 64*1024), 16<<20)
	for sc.Scan() {
		line := bytes.TrimSpace(sc.Bytes())
		if len(line) == 0 {
			continue
		}
		var e Event
		if err := json.Unmarshal(line, &e); err != nil {
			logError("ingest: bad line: " + err.Error())
			continue
		}
		urgent = urgent || e.Type == "session_end"
		evs = append(evs, enrich(cfg, e, *agent, *integration))
	}
	if len(evs) == 0 {
		return nil
	}
	if err := enqueue(cfg, evs); err != nil {
		return err
	}
	maybeSpawnFlush(urgent)
	return nil
}

func enrich(cfg *Config, e Event, agent, integration string) Event {
	e.Agent = firstNonEmpty(e.Agent, agent, "custom")
	e.Integration = firstNonEmpty(e.Integration, integration)
	if e.Machine == "" {
		e.Machine = cfg.machine()
	}
	if e.TS == 0 {
		e.TS = nowMs()
	}
	if e.Type == "" {
		e.Type = "activity"
	}
	for i := range e.Files {
		f := &e.Files[i]
		if !isAbs(f.Path) && e.Cwd != "" {
			f.Path = filepath.Join(e.Cwd, f.Path)
		}
		if f.Project == "" {
			f.Project = projectRoot(f.Path, isDir(f.Path))
		}
	}
	if e.Type == "tool" && len(e.ToolInput) > 0 {
		in := e.ToolInput
		e.ToolInput = nil
		return toolEvent(e, e.Tool, json.RawMessage(in))
	}
	fillProject(&e)
	return e
}

// cmdHeartbeat lets scripts and unsupported tools report activity manually.
func cmdHeartbeat(args []string) error {
	fs := flag.NewFlagSet("heartbeat", flag.ExitOnError)
	agent := fs.String("agent", "custom", "agent id (e.g. aider, my-bot)")
	file := fs.String("file", "", "file that was touched")
	cwd := fs.String("cwd", "", "working directory (default: current)")
	typ := fs.String("type", "activity", "session_start|prompt|tool|file|turn_end|session_end|activity")
	session := fs.String("session", "", "session id (default: one per agent+directory+day)")
	tool := fs.String("tool", "", "tool name")
	write := fs.Bool("write", false, "the file was modified")
	model := fs.String("model", "", "model id")
	duration := fs.Int64("duration", 0, "duration in seconds (turn_end)")
	quiet := fs.Bool("quiet", false, "no output, queue only")
	_ = fs.Parse(args)
	cfg := loadConfig()
	if cfg.ServerURL == "" {
		return errors.New("not configured: run `vibetime setup`")
	}
	dir := *cwd
	if dir == "" {
		dir, _ = os.Getwd()
	}
	sid := *session
	if sid == "" {
		sid = fmt.Sprintf("cli-%s-%s", shortHash(dir), timeDay())
	}
	e := Event{Agent: *agent, Integration: "cli", Session: sid, Cwd: dir, Type: *typ, Tool: *tool,
		Model: *model, IsWrite: *write, DurationMs: *duration * 1000, Machine: cfg.machine()}
	if *file != "" {
		f := *file
		if !isAbs(f) {
			f = filepath.Join(dir, f)
		}
		t := e.Type
		e = toolEvent(e, firstNonEmpty(*tool, "file"), map[string]any{"file_path": f})
		if t != "activity" {
			e.Type = t
		}
		e.IsWrite = *write
	} else {
		fillProject(&e)
	}
	if err := enqueue(cfg, []Event{e}); err != nil {
		return err
	}
	if *quiet {
		maybeSpawnFlush(false)
		return nil
	}
	n, err := flush(cfg)
	if err != nil {
		return err
	}
	fmt.Printf("ok, sent %d event(s)\n", n)
	return nil
}

func firstNonEmpty(xs ...string) string {
	for _, x := range xs {
		if x != "" {
			return x
		}
	}
	return ""
}
