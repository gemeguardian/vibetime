package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

// Config lives in ~/.vibetime/config.json (VIBETIME_HOME overrides the directory).
type Config struct {
	ServerURL     string                      `json:"server_url"`
	APIKey        string                      `json:"api_key"`
	Account       string                      `json:"account,omitempty"` // login the token belongs to
	Machine       string                      `json:"machine,omitempty"`
	Lang          string                      `json:"lang,omitempty"`            // ru|en for text output
	HideFileNames bool                        `json:"hide_file_names,omitempty"` // send only extensions
	NoCommands    bool                        `json:"no_commands,omitempty"`     // never send shell commands
	NoTitles      bool                        `json:"no_titles,omitempty"`       // never send prompt-based titles
	Integrations  map[string]IntegrationState `json:"integrations,omitempty"`
	OpencodeForks []string                    `json:"opencode_forks,omitempty"` // extra OpenCode-compatible CLIs
	Skipped       []string                    `json:"skipped,omitempty"`        // tools the user unticked in setup
}

// forks returns the normalized OpenCode fork names from the config.
func (c *Config) forks() []string {
	var out []string
	for _, f := range c.OpencodeForks {
		f = strings.Trim(slugRe.ReplaceAllString(strings.ToLower(strings.TrimSpace(f)), "-"), "-")
		if f != "" && f != "opencode" {
			out = append(out, f)
		}
	}
	return out
}

type IntegrationState struct {
	Method      string   `json:"method"` // hooks | plugin | mcp
	Paths       []string `json:"paths"`
	InstalledAt string   `json:"installed_at"`
	MCP         bool     `json:"mcp,omitempty"` // stats MCP server also added
}

func homeDir() string {
	h, err := os.UserHomeDir()
	if err != nil || h == "" {
		return "."
	}
	return h
}

func vtDir() string {
	if d := os.Getenv("VIBETIME_HOME"); d != "" {
		return d
	}
	return filepath.Join(homeDir(), ".vibetime")
}

func vtPath(parts ...string) string { return filepath.Join(append([]string{vtDir()}, parts...)...) }

func binName() string {
	if runtime.GOOS == "windows" {
		return "vibetime.exe"
	}
	return "vibetime"
}

// stableBin is where setup puts the binary; every hook points here.
func stableBin() string { return vtPath("bin", binName()) }

func loadConfig() *Config {
	c := &Config{}
	if b, err := os.ReadFile(vtPath("config.json")); err == nil {
		_ = json.Unmarshal(b, c)
	}
	if v := os.Getenv("VIBETIME_SERVER"); v != "" {
		c.ServerURL = v
	}
	if v := os.Getenv("VIBETIME_KEY"); v != "" {
		c.APIKey = v
	}
	c.ServerURL = strings.TrimRight(strings.TrimSpace(c.ServerURL), "/")
	if c.Integrations == nil {
		c.Integrations = map[string]IntegrationState{}
	}
	return c
}

func (c *Config) save() error {
	if err := os.MkdirAll(vtDir(), 0o700); err != nil {
		return err
	}
	b, _ := json.MarshalIndent(c, "", "  ")
	return writeFileAtomic(vtPath("config.json"), append(b, '\n'), 0o600)
}

func (c *Config) machine() string {
	if c.Machine != "" {
		return c.Machine
	}
	h, _ := os.Hostname()
	if i := strings.IndexByte(h, '.'); i > 0 {
		h = h[:i]
	}
	if h == "" {
		h = "unknown"
	}
	return h
}

func (c *Config) lang() string {
	if c.Lang == "ru" || c.Lang == "en" {
		return c.Lang
	}
	for _, k := range []string{"LC_ALL", "LC_MESSAGES", "LANG"} {
		if v := os.Getenv(k); v != "" {
			if strings.HasPrefix(strings.ToLower(v), "ru") {
				return "ru"
			}
			break
		}
	}
	return "en"
}

// hasTracking reports whether an agent already has a hook/plugin integration,
// so an MCP server started by it must not double count.
func (c *Config) hasTracking(agent string) bool {
	st, ok := c.Integrations[agent]
	return ok && (st.Method == "hooks" || st.Method == "plugin")
}

func writeFileAtomic(path string, data []byte, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	if st, err := os.Stat(path); err == nil {
		mode = st.Mode().Perm()
	}
	tmp := fmt.Sprintf("%s.vt%d.tmp", path, os.Getpid())
	if err := os.WriteFile(tmp, data, mode); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		os.Remove(tmp)
		return err
	}
	return nil
}

// logError appends to ~/.vibetime/vibetime.log (rotated at 1 MB). Never fails.
func logError(msg string) {
	p := vtPath("vibetime.log")
	if st, err := os.Stat(p); err == nil && st.Size() > 1<<20 {
		_ = os.Rename(p, p+".1")
	}
	_ = os.MkdirAll(vtDir(), 0o700)
	f, err := os.OpenFile(p, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	fmt.Fprintf(f, "%s %s\n", time.Now().Format(time.RFC3339), strings.TrimSpace(msg))
}

func nowMs() int64 { return time.Now().UnixMilli() }

func splitList(s string) []string {
	var out []string
	for _, p := range strings.Split(s, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out = append(out, p)
		}
	}
	return out
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}
