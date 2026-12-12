package main

import (
	"encoding/json"
	"path/filepath"
	"regexp"
	"strings"
)

// Tool-call parsing shared by every agent: which files were touched, was it a write,
// how many lines changed, which shell command ran.

var writeTools = map[string]bool{
	"edit": true, "write": true, "multiedit": true, "apply_patch": true, "patch": true,
	"notebookedit": true, "edit_file": true, "create_file_with_contents": true, "write_to_file": true,
	"replace_file_content": true, "multi_replace_file_content": true, "str_replace": true,
	"str_replace_editor": true, "str_replace_based_edit_tool": true, "create_file": true,
	"write_file": true, "multi_edit": true, "insert": true, "replace": true, "create": true,
	"search_replace": true, "edit_notebook": true, "delete_file": true, "file_write": true,
	"file_edit": true, "applypatch": true, "editfile": true, "writefile": true, "fs_write": true,
	"strreplace": true, "multiedit_file": true, "edit_files": true,
}

var fileKeys = []string{"filePath", "file_path", "filepath", "path", "file", "notebook_path",
	"target_file", "TargetFile", "AbsolutePath", "absolute_path", "filename", "File", "Path",
	"DirectoryPath", "SearchPath", "target_directory", "dir_path", "uri"}
var commandKeys = []string{"command", "cmd", "CommandLine", "command_line", "script", "commandLine"}
var workdirKeys = []string{"workdir", "cwd", "Cwd", "directory", "working_directory", "workingDirectory", "dir"}

var (
	patchFileRe = regexp.MustCompile(`(?m)^\*\*\* (?:Update|Add|Delete) File: (.+)$`)
	moveRe      = regexp.MustCompile(`(?m)^\*\*\* Move to: (.+)$`)
	diffFileRe  = regexp.MustCompile(`(?m)^\+\+\+ (?:b/)?(\S+)`)
)

func isWriteTool(name string) bool {
	n := strings.ToLower(name)
	if i := strings.LastIndexAny(n, ".:/"); i >= 0 { // mcp__fs__write_file, fs.write ...
		n = n[i+1:]
	}
	n = strings.TrimPrefix(n, "mcp__")
	if writeTools[n] {
		return true
	}
	if i := strings.LastIndex(n, "__"); i >= 0 && writeTools[n[i+2:]] {
		return true
	}
	return false
}

// asMap turns a tool input (object or JSON string) into a map.
func asMap(v any) map[string]any {
	switch t := v.(type) {
	case map[string]any:
		return t
	case string:
		if strings.HasPrefix(strings.TrimSpace(t), "{") {
			var m map[string]any
			if json.Unmarshal([]byte(t), &m) == nil {
				return m
			}
		}
	case json.RawMessage:
		var m map[string]any
		if json.Unmarshal(t, &m) == nil {
			return m
		}
		var s string
		if json.Unmarshal(t, &s) == nil {
			return asMap(s)
		}
	}
	return map[string]any{}
}

func str(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			switch t := v.(type) {
			case string:
				if t != "" {
					return t
				}
			case float64:
				return strings.TrimRight(strings.TrimRight(jsonNum(t), "0"), ".")
			}
		}
	}
	return ""
}

func jsonNum(f float64) string {
	b, _ := json.Marshal(f)
	return string(b)
}

func num(m map[string]any, keys ...string) int64 {
	for _, k := range keys {
		switch t := m[k].(type) {
		case float64:
			return int64(t)
		case json.Number:
			n, _ := t.Int64()
			return n
		}
	}
	return 0
}

func sub(m map[string]any, key string) map[string]any {
	if v, ok := m[key].(map[string]any); ok {
		return v
	}
	return map[string]any{}
}

func cleanPath(s string) string {
	s = strings.TrimSpace(s)
	s = strings.Trim(s, `"'`)
	s = strings.TrimPrefix(s, "file://")
	return s
}

func filesFromInput(in map[string]any, patch string) []string {
	var files []string
	seen := map[string]bool{}
	add := func(s string) {
		s = cleanPath(s)
		if s != "" && len(s) < 1024 && !strings.ContainsAny(s, "\n*?") && !seen[s] {
			seen[s] = true
			files = append(files, s)
		}
	}
	for _, k := range fileKeys {
		if v, ok := in[k].(string); ok {
			add(v)
		}
	}
	for _, k := range []string{"paths", "file_paths", "filePaths", "files", "edits", "targets"} {
		if arr, ok := in[k].([]any); ok {
			for i, it := range arr {
				if i >= 20 {
					break
				}
				switch t := it.(type) {
				case string:
					if k != "edits" {
						add(t)
					}
				case map[string]any:
					for _, fk := range fileKeys {
						if s, ok := t[fk].(string); ok {
							add(s)
						}
					}
				}
			}
		}
	}
	if patch != "" {
		for _, m := range patchFileRe.FindAllStringSubmatch(patch, 20) {
			add(m[1])
		}
		for _, m := range moveRe.FindAllStringSubmatch(patch, 20) {
			add(m[1])
		}
		if len(files) == 0 {
			for _, m := range diffFileRe.FindAllStringSubmatch(patch, 20) {
				if m[1] != "/dev/null" {
					add(m[1])
				}
			}
		}
	}
	return files
}

// patchText finds an apply_patch / unified diff body in the input.
func patchText(in map[string]any) string {
	for _, k := range []string{"patchText", "patch", "input", "diff", "patch_text"} {
		if s, ok := in[k].(string); ok && len(s) > 10 {
			return s
		}
	}
	// codex: {"command": ["apply_patch", "*** Begin Patch ..."]}
	if arr, ok := in["command"].([]any); ok {
		for _, it := range arr {
			if s, ok := it.(string); ok && strings.Contains(s, "*** Begin Patch") {
				return s
			}
		}
	}
	if s, ok := in["command"].(string); ok && strings.Contains(s, "*** Begin Patch") {
		return s
	}
	return ""
}

func commandFromInput(in map[string]any) string {
	for _, k := range commandKeys {
		switch t := in[k].(type) {
		case string:
			if t != "" {
				return t
			}
		case []any: // ["bash", "-lc", "cargo build"]
			var parts []string
			for _, p := range t {
				if s, ok := p.(string); ok {
					parts = append(parts, s)
				}
			}
			if len(parts) >= 3 && (parts[1] == "-lc" || parts[1] == "-c") {
				return parts[len(parts)-1]
			}
			return strings.Join(parts, " ")
		}
	}
	return ""
}

// lineDelta counts added/removed lines for an edit described by old/new text pairs,
// full contents of a written file or a patch.
func lineDelta(tool string, in map[string]any, patch string) (added, removed int) {
	pair := func(o, n string) {
		a, r := diffCount(o, n)
		added += a
		removed += r
	}
	oldKeys := []string{"old_string", "oldString", "old_str", "old_text", "oldText", "TargetContent", "search"}
	newKeys := []string{"new_string", "newString", "new_str", "new_text", "newText", "ReplacementContent", "replace"}
	found := false
	oldText, newText := str(in, oldKeys...), str(in, newKeys...)
	if _, ok := in[oldKeys[0]]; ok || oldText != "" || newText != "" {
		if _, isStr := firstPresent(in, newKeys); isStr {
			pair(oldText, newText)
			found = true
		}
	}
	for _, k := range []string{"edits", "ReplacementChunks", "replacements", "changes"} {
		if arr, ok := in[k].([]any); ok {
			for _, it := range arr {
				if m, ok := it.(map[string]any); ok {
					pair(str(m, oldKeys...), str(m, newKeys...))
					found = true
				}
			}
		}
	}
	if found {
		return
	}
	if patch != "" {
		for _, l := range strings.Split(patch, "\n") {
			switch {
			case strings.HasPrefix(l, "+++"), strings.HasPrefix(l, "---"):
			case strings.HasPrefix(l, "+"):
				added++
			case strings.HasPrefix(l, "-"):
				removed++
			}
		}
		return
	}
	if isWriteTool(tool) {
		if c := str(in, "content", "contents", "CodeContent", "file_text", "text", "code"); c != "" {
			added = countLines(c)
		}
	}
	return
}

func firstPresent(m map[string]any, keys []string) (string, bool) {
	for _, k := range keys {
		if s, ok := m[k].(string); ok {
			return s, true
		}
	}
	return "", false
}

func countLines(s string) int {
	if s == "" {
		return 0
	}
	n := strings.Count(s, "\n")
	if !strings.HasSuffix(s, "\n") {
		n++
	}
	return n
}

// diffCount returns lines added/removed between two snippets (LCS on lines, trimmed).
func diffCount(a, b string) (added, removed int) {
	if a == b {
		return 0, 0
	}
	x := splitLines(a)
	y := splitLines(b)
	for len(x) > 0 && len(y) > 0 && x[0] == y[0] {
		x, y = x[1:], y[1:]
	}
	for len(x) > 0 && len(y) > 0 && x[len(x)-1] == y[len(y)-1] {
		x, y = x[:len(x)-1], y[:len(y)-1]
	}
	added, removed = len(y), len(x)
	if added == 0 || removed == 0 || added > 4_000_000/removed {
		return added, removed
	}
	// The LCS length is symmetric. Keep one row for the shorter side,
	// carrying its previous diagonal value across each update.
	if len(y) > len(x) {
		x, y = y, x
	}
	row := make([]int, len(y)+1)
	for _, a := range x {
		diag := 0
		for j, b := range y {
			above := row[j+1]
			if a == b {
				row[j+1] = diag + 1
			} else {
				row[j+1] = max(above, row[j])
			}
			diag = above
		}
	}
	common := row[len(y)]
	return added - common, removed - common
}

func splitLines(s string) []string {
	if s == "" {
		return nil
	}
	return strings.Split(strings.TrimSuffix(s, "\n"), "\n")
}

// toolEvent builds a "tool" event from a tool call: files (absolute) with their project,
// write flag, line counts, and the shell command for language hints.
func toolEvent(e Event, tool string, input any) Event {
	in := asMap(input)
	e.Type = "tool"
	e.Tool = truncate(tool, 80)
	e.IsWrite = e.IsWrite || isWriteTool(tool)
	base := e.Cwd
	if wd := str(in, workdirKeys...); wd != "" && isAbs(wd) {
		base = wd
	}
	patch := patchText(in)
	for i, f := range filesFromInput(in, patch) {
		if i >= 10 {
			break
		}
		if !isAbs(f) && base != "" {
			f = filepath.Join(base, f)
		}
		dir := isDir(f)
		e.Files = append(e.Files, FileRef{Path: f, Project: projectRoot(f, dir)})
	}
	if e.IsWrite {
		e.LinesAdded, e.LinesRemoved = lineDelta(tool, in, patch)
	}
	if cmd := commandFromInput(in); cmd != "" && len(e.Files) == 0 {
		e.Command = truncate(cmd, 200)
		for _, p := range pathsInCommand(cmd) {
			if r := projectRoot(p, isDir(p)); r != "" && r != serverProject {
				e.Project = r
				break
			}
		}
	}
	if e.Project == "" && base != e.Cwd && base != "" {
		e.Project = projectRoot(base, true)
	}
	fillProject(&e)
	return e
}
