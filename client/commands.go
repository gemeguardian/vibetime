package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"runtime"
	"strings"
	"time"
)

func timeDay() string { return time.Now().Format("20060102") }

type breakdown struct {
	Name    string  `json:"name"`
	Label   string  `json:"label"`
	Text    string  `json:"text"`
	Percent float64 `json:"percent"`
}

type summary struct {
	Range         string      `json:"range"`
	Text          string      `json:"text"`
	HumanReadable string      `json:"human_readable"`
	TotalSeconds  float64     `json:"total_seconds"`
	Languages     []breakdown `json:"languages"`
	Projects      []breakdown `json:"projects"`
	Agents        []breakdown `json:"agents"`
	Models        []breakdown `json:"models"`
	Machines      []breakdown `json:"machines"`
}

func fetchSummary(cfg *Config, rng, project, agent string, out any) error {
	q := url.Values{"range": {rng}, "lang": {cfg.lang()}, "limit": {"10"}}
	if project != "" {
		q.Set("project", project)
	}
	if agent != "" {
		q.Set("agent", agent)
	}
	return apiGet(cfg, "/api/v1/stats?"+q.Encode(), out)
}

func formatSummary(s *summary, lang string) string {
	var b strings.Builder
	b.WriteString(s.HumanReadable + "\n")
	titles := map[string][2]string{"languages": {"Languages", "Языки"}, "projects": {"Projects", "Проекты"},
		"agents": {"Agents", "Агенты"}, "models": {"Models", "Модели"}, "machines": {"Machines", "Машины"}}
	for _, dim := range []struct {
		key   string
		items []breakdown
	}{{"languages", s.Languages}, {"projects", s.Projects}, {"agents", s.Agents}, {"models", s.Models}, {"machines", s.Machines}} {
		if len(dim.items) == 0 || (dim.key == "machines" && len(dim.items) < 2) {
			continue
		}
		t := titles[dim.key][0]
		if lang == "ru" {
			t = titles[dim.key][1]
		}
		b.WriteString("\n" + t + ":\n")
		for i, it := range dim.items {
			if i >= 8 {
				break
			}
			name := it.Name
			if it.Label != "" {
				name = it.Label
			}
			fmt.Fprintf(&b, "  %-28s %-20s %5.1f%%\n", name, it.Text, it.Percent)
		}
	}
	return b.String()
}

func cmdStats(args []string) error {
	fs := flag.NewFlagSet("stats", flag.ExitOnError)
	rng := fs.String("range", "today", "today, yesterday, this_week, last_7_days, this_month, last_30_days, this_year, all_time ...")
	asJSON := fs.Bool("json", false, "raw JSON")
	project := fs.String("project", "", "filter by project")
	agent := fs.String("agent", "", "filter by agent")
	_ = fs.Parse(args)
	cfg := loadConfig()
	_, _ = flush(cfg) // include what is still queued locally
	var s summary
	var raw json.RawMessage
	var out any = &s
	if *asJSON {
		out = &raw
	}
	if err := fetchSummary(cfg, *rng, *project, *agent, out); err != nil {
		return err
	}
	if *asJSON {
		fmt.Println(string(raw))
	} else {
		fmt.Print(formatSummary(&s, cfg.lang()))
	}
	return nil
}

type agentStatus struct {
	Name         string   `json:"name"`
	Label        string   `json:"label"`
	Sessions     int      `json:"sessions"`
	LastActivity string   `json:"last_activity"`
	Integrations []string `json:"integrations"`
}

func cmdStatus(args []string) error {
	cfg := loadConfig()
	fmt.Printf("vibetime %s (%s/%s)\n", Version, runtime.GOOS, runtime.GOARCH)
	fmt.Printf("config:   %s\n", vtPath("config.json"))
	if cfg.ServerURL == "" {
		fmt.Println("server:   not configured — run `vibetime setup`")
		return nil
	}
	var pr pingResp
	pingErr := apiGet(cfg, "/api/v1/ping", &pr)
	if pingErr != nil {
		fmt.Printf("server:   %s — ✗ %v\n", cfg.ServerURL, pingErr)
	} else {
		cfg.setEventGzip(pr.EventGzip)
		fmt.Printf("server:   %s — ✓ ok (server %s)\n", cfg.ServerURL, pr.Version)
		if pr.User != "" {
			fmt.Printf("account:  %s\n", pr.User)
		}
		if pr.Client != "" && pr.Client != Version && !strings.HasSuffix(Version, "-dev") {
			fmt.Printf("          client %s is available: `vibetime update`\n", pr.Client)
		}
	}
	fmt.Printf("machine:  %s\n", cfg.machine())
	fmt.Printf("queue:    %d event(s) waiting\n", queuedEvents())
	if b, err := os.ReadFile(vtPath("last_flush")); err == nil {
		fmt.Printf("last sent: %s\n", strings.TrimSpace(string(b)))
	}
	if b, err := os.ReadFile(vtPath("last_error")); err == nil {
		fmt.Printf("last error: %s\n", strings.TrimSpace(string(b)))
	}
	remote := map[string]agentStatus{}
	var st struct {
		Agents []agentStatus `json:"agents"`
	}
	if pingErr == nil && apiGet(cfg, "/api/v1/status?machine="+url.QueryEscape(cfg.machine()), &st) == nil {
		for _, a := range st.Agents {
			remote[a.Name] = a
		}
	}
	fmt.Println("\nintegrations:")
	any := false
	for _, it := range allIntegrations() {
		_, tracked := cfg.Integrations[it.id]
		if !tracked && !it.detect() {
			continue
		}
		any = true
		state := "✓ installed"
		if !it.installed() {
			if tracked {
				state = "✗ missing (run `vibetime setup`)"
			} else if contains(cfg.Skipped, it.id) {
				state = "· skipped (your choice)"
			} else {
				state = "· found, not installed"
			}
		}
		last := ""
		if r, ok := remote[it.id]; ok && r.LastActivity != "" {
			last = "last event " + r.LastActivity
		}
		fmt.Printf("  %-28s %-7s %-34s %s\n", it.label, it.method, state, last)
	}
	if !any {
		fmt.Println("  none detected")
	}
	return nil
}

func cmdUpdate(args []string) error {
	cfg := loadConfig()
	var pr pingResp
	if err := apiGet(cfg, "/api/v1/ping", &pr); err != nil {
		return err
	}
	if pr.Client == "" {
		return errors.New("server has no client builds")
	}
	if pr.Client == Version && !contains(args, "--force") {
		fmt.Println("already up to date:", Version)
		return nil
	}
	u := fmt.Sprintf("%s/download/%s/%s", cfg.ServerURL, runtime.GOOS, runtime.GOARCH)
	resp, err := http.Get(u)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("download %s: %s", u, resp.Status)
	}
	tmp := stableBin() + ".download"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o755)
	if err != nil {
		return err
	}
	if _, err := io.Copy(f, resp.Body); err != nil {
		f.Close()
		return err
	}
	f.Close()
	if err := copyFile(tmp, stableBin()); err != nil {
		return err
	}
	os.Remove(tmp)
	fmt.Printf("updated %s -> %s\n", Version, pr.Client)
	return nil
}
