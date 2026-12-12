package main

import (
	"bufio"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"time"
)

func ttyReader() *bufio.Reader {
	if st, err := os.Stdin.Stat(); err == nil && st.Mode()&os.ModeCharDevice != 0 {
		return bufio.NewReader(os.Stdin)
	}
	name := "/dev/tty"
	if runtime.GOOS == "windows" {
		name = "CONIN$"
	}
	if f, err := os.Open(name); err == nil {
		return bufio.NewReader(f)
	}
	return nil
}

func ask(r *bufio.Reader, prompt, def string) string {
	if r == nil {
		return def
	}
	if def != "" {
		fmt.Printf("%s [%s]: ", prompt, def)
	} else {
		fmt.Printf("%s: ", prompt)
	}
	line, _ := r.ReadString('\n')
	if line = strings.TrimSpace(line); line != "" {
		return line
	}
	return def
}

type pingResp struct {
	OK        bool   `json:"ok"`
	EventGzip bool   `json:"event_gzip"`
	Version   string `json:"version"`
	Client    string `json:"client_version"`
	User      string `json:"user"`
}

func cmdSetup(args []string) error {
	fs := flag.NewFlagSet("setup", flag.ExitOnError)
	server := fs.String("server", "", "vibetime server URL, e.g. https://vibe.example.com")
	key := fs.String("key", "", "one-time install code (vte_...) or API key; empty: sign in in the browser")
	machine := fs.String("machine", "", "machine name shown in stats (default: hostname)")
	only := fs.String("only", "", "comma separated tool ids to install")
	skip := fs.String("skip", "", "comma separated tool ids to skip")
	_ = fs.Bool("with-mcp", false, "deprecated, ignored (the stats MCP tool was removed)")
	yes := fs.Bool("yes", false, "non-interactive")
	dry := fs.Bool("dry-run", false, "only show what would be done")
	noInstall := fs.Bool("login-only", false, "only save server and key")
	lang := fs.String("lang", "", "language of text output: ru|en (default: from $LANG)")
	_ = fs.Parse(args)

	cfg := loadConfig()
	var tty *bufio.Reader
	if !*yes {
		tty = ttyReader()
	}
	if *server != "" {
		cfg.ServerURL = strings.TrimRight(*server, "/")
	}
	code := ""
	if k := strings.TrimSpace(*key); strings.HasPrefix(k, enrollPrefix) {
		code = k
	} else if k != "" {
		cfg.APIKey = k
	}
	if *machine != "" {
		cfg.Machine = *machine
	}
	if *lang == "ru" || *lang == "en" {
		cfg.Lang = *lang
	} else if cfg.Lang == "" {
		cfg.Lang = cfg.lang() // freeze the shell's language for agents started without $LANG
	}
	if cfg.ServerURL == "" {
		cfg.ServerURL = strings.TrimRight(ask(tty, "vibetime server URL", ""), "/")
	}
	if cfg.ServerURL == "" {
		return errors.New("server URL is required: vibetime setup --server URL")
	}
	cfg.ServerURL = normServer(cfg.ServerURL)
	switch {
	case code != "":
		if err := enroll(cfg, code); err != nil {
			return err
		}
	case cfg.APIKey == "" && tty != nil && !*dry:
		if err := deviceLogin(cfg, true); err != nil {
			return err
		}
	case cfg.APIKey == "":
		return errors.New(tr(cfg, "not signed in: run `vibetime login` or pass an install code from the account page: vibetime setup --key vte_...",
			"вход не выполнен: запусти `vibetime login` или передай код установки со страницы аккаунта: vibetime setup --key vte_..."))
	}
	var pr pingResp
	err := apiGet(cfg, "/api/v1/ping", &pr)
	if errors.Is(err, errUnauthorized) && code == "" && tty != nil && !*dry {
		// the saved token or the old server key is no longer accepted: sign in again
		fmt.Println(tr(cfg, "The saved key is no longer accepted.", "Сохранённый ключ больше не принимается."))
		cfg.APIKey, cfg.Account = "", ""
		if err = deviceLogin(cfg, true); err != nil {
			return err
		}
		err = apiGet(cfg, "/api/v1/ping", &pr)
	}
	if err != nil {
		return fmt.Errorf("cannot reach %s: %v", cfg.ServerURL, err)
	}
	if pr.User != "" {
		cfg.Account = pr.User
	}
	fmt.Printf("✓ connected to %s (server %s) as machine %q\n", cfg.ServerURL, pr.Version, cfg.machine())
	if cfg.Account != "" {
		fmt.Printf("  %s %s\n", tr(cfg, "account:", "аккаунт:"), cfg.Account)
	}

	bin, err := installSelf(*dry)
	if err != nil {
		return err
	}
	if !*dry {
		cfg.setEventGzip(pr.EventGzip)
	}
	if *noInstall {
		if *dry {
			return nil
		}
		return cfg.save()
	}
	onlyL, skipL := splitList(*only), splitList(*skip)
	var cands []*integration
	for _, it := range allIntegrations() {
		if len(onlyL) > 0 && !contains(onlyL, it.id) || contains(skipL, it.id) {
			continue
		}
		if len(onlyL) == 0 && !it.detect() {
			continue
		}
		cands = append(cands, it)
	}
	chosen := map[string]bool{}
	interactive := tty != nil && len(onlyL) == 0 && isTerminal(os.Stdout) && len(cands) > 0
	for _, it := range cands {
		// --only is explicit; otherwise keep what the user unticked last time
		chosen[it.id] = len(onlyL) > 0 || !contains(cfg.Skipped, it.id)
	}
	if interactive {
		fmt.Println()
		ok, err := pickTUI(ttyFile(), cfg, cands, chosen)
		if err == errPickAborted {
			fmt.Println(tr(cfg, "Cancelled, integrations unchanged.", "Отменено, интеграции не тронуты."))
			return cfg.save()
		}
		if !ok {
			pickIntegrations(tty, cfg, cands, chosen)
		}
	}
	for _, it := range cands {
		if chosen[it.id] {
			cfg.Skipped = without(cfg.Skipped, it.id)
		} else if (interactive || len(onlyL) > 0) && !contains(cfg.Skipped, it.id) {
			cfg.Skipped = append(cfg.Skipped, it.id)
		}
	}
	fmt.Println()
	var notes []string
	for _, it := range cands {
		if !chosen[it.id] {
			_, tracked := cfg.Integrations[it.id]
			if !interactive || !tracked && !it.installed() {
				continue
			}
			if *dry {
				fmt.Printf("  would remove   %-28s\n", it.label)
				continue
			}
			paths, err := it.uninstall()
			if err != nil {
				fmt.Printf("  ✗ %-28s %v\n", it.label, err)
				continue
			}
			delete(cfg.Integrations, it.id)
			fmt.Printf("  − %-28s %s %s\n", it.label, tr(cfg, "removed", "удалено"), prettyPaths(paths))
			continue
		}
		if *dry {
			fmt.Printf("  would install  %-28s via %s\n", it.label, it.method)
			continue
		}
		// the tool moved from MCP-only to hooks/plugin: drop the old MCP tracker first
		if old, ok := cfg.Integrations[it.id]; ok && old.Method == "mcp" && it.method != "mcp" && it.mcp != nil {
			_ = it.mcp.uninstall()
		}
		paths, err := it.install(bin)
		if err != nil {
			fmt.Printf("  ✗ %-28s %v\n", it.label, err)
			continue
		}
		st := IntegrationState{Method: it.method, Paths: paths, InstalledAt: time.Now().Format(time.RFC3339)}
		// older clients could add the stats-only MCP server next to hooks (--with-mcp): drop it
		if old, ok := cfg.Integrations[it.id]; ok && old.MCP && it.mcp != nil && it.method != "mcp" {
			_ = it.mcp.uninstall()
		}
		cfg.Integrations[it.id] = st
		fmt.Printf("  ✓ %-28s %-7s %s\n", it.label, it.method, prettyPaths(st.Paths))
		if it.note != "" {
			notes = append(notes, it.label+": "+it.note)
		}
	}
	if n := len(cands) - countTrue(chosen); n > 0 && !interactive && len(onlyL) == 0 {
		fmt.Printf("  %s\n", tr(cfg, fmt.Sprintf("%d tool(s) skipped by your earlier choice; run `vibetime setup` in a terminal to change it", n),
			fmt.Sprintf("пропущено по твоему выбору: %d; изменить — `vibetime setup` в терминале", n)))
	}
	if *dry {
		return nil
	}
	if err := cfg.save(); err != nil {
		return err
	}
	if len(cfg.Integrations) == 0 {
		fmt.Println("  no supported AI coding tools found — install one and run `vibetime setup` again")
	}
	fmt.Println()
	for _, n := range notes {
		fmt.Println("  note — " + n)
	}
	fmt.Println("Done. Restart running agents so they load the hooks. Check with `vibetime status`.")
	return nil
}

func prettyPaths(ps []string) string {
	home := homeDir()
	var out []string
	seen := map[string]bool{}
	for _, p := range ps {
		if strings.HasPrefix(p, home) {
			p = "~" + strings.TrimPrefix(p, home)
		}
		if !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	return strings.Join(out, ", ")
}

// installSelf copies the running binary to ~/.vibetime/bin (hooks point there, so the
// download location doesn't matter) and links it into PATH when possible.
func installSelf(dry bool) (string, error) {
	dst := stableBin()
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	if r, err := filepath.EvalSymlinks(exe); err == nil {
		exe = r
	}
	if dry {
		return dst, nil
	}
	if exe != dst {
		if err := copyFile(exe, dst); err != nil {
			return "", fmt.Errorf("install binary: %w", err)
		}
	}
	if runtime.GOOS != "windows" {
		linked := ""
		for _, d := range []string{"/usr/local/bin", h(".local", "bin")} {
			if !isDir(d) {
				continue
			}
			link := filepath.Join(d, "vibetime")
			if fi, err := os.Lstat(link); err == nil {
				if fi.Mode()&os.ModeSymlink == 0 {
					continue // a real file we didn't create
				}
				t, _ := os.Readlink(link)
				if t == dst {
					linked = link
					break
				}
				if t != "" && exists(t) && !strings.HasPrefix(t, homeDir()+string(os.PathSeparator)) {
					continue // another user's vibetime: leave it alone
				}
				if os.Remove(link) != nil {
					continue
				}
			}
			if os.Symlink(dst, link) == nil {
				linked = link
				break
			}
		}
		if linked != "" {
			fmt.Printf("✓ installed %s (linked from %s)\n", prettyPaths([]string{dst}), linked)
		} else {
			fmt.Printf("✓ installed %s (add %s to PATH)\n", prettyPaths([]string{dst}), filepath.Dir(dst))
		}
	} else {
		fmt.Printf("✓ installed %s\n", dst)
	}
	return dst, nil
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	tmp := dst + ".new"
	out, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o755)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	out.Close()
	if runtime.GOOS == "windows" && exists(dst) {
		// a running exe can be renamed, not overwritten; old copies still running (MCP servers,
		// an open setup) stay locked, so fall back to a unique name and sweep them later
		olds, _ := filepath.Glob(dst + ".old*")
		for _, o := range olds {
			_ = os.Remove(o)
		}
		if os.Rename(dst, dst+".old") != nil {
			_ = os.Rename(dst, fmt.Sprintf("%s.old-%d", dst, time.Now().UnixNano()))
		}
	}
	return os.Rename(tmp, dst)
}

func cmdUninstall(args []string) error {
	fs := flag.NewFlagSet("uninstall", flag.ExitOnError)
	only := fs.String("only", "", "comma separated tool ids")
	purge := fs.Bool("purge", false, "also delete ~/.vibetime (config, queue, binary)")
	_ = fs.Parse(args)
	cfg := loadConfig()
	onlyL := splitList(*only)
	integrations := allIntegrations()
	for _, it := range integrations {
		if len(onlyL) > 0 && !contains(onlyL, it.id) {
			continue
		}
		_, tracked := cfg.Integrations[it.id]
		if !tracked && !it.installed() {
			continue
		}
		paths, err := it.uninstall()
		if it.mcp != nil && cfg.Integrations[it.id].MCP {
			_ = it.mcp.uninstall()
		}
		if err != nil {
			fmt.Printf("  ✗ %-28s %v\n", it.label, err)
			continue
		}
		delete(cfg.Integrations, it.id)
		fmt.Printf("  ✓ removed from %-20s %s\n", it.label, prettyPaths(paths))
	}
	for _, id := range onlyL { // keep `vibetime setup` (and setup after update) from bringing it back
		if !contains(cfg.Skipped, id) && slices.ContainsFunc(integrations, func(it *integration) bool { return it.id == id }) {
			cfg.Skipped = append(cfg.Skipped, id)
		}
	}
	if *purge && len(onlyL) == 0 {
		_, _ = flush(cfg)
		for _, d := range []string{"/usr/local/bin/vibetime", h(".local", "bin", "vibetime")} {
			if t, err := os.Readlink(d); err == nil && t == stableBin() {
				os.Remove(d)
			}
		}
		fmt.Println("  ✓ removed", vtDir())
		return purgeDir(vtDir())
	}
	return cfg.save()
}

func cmdIntegrations(args []string) error {
	cfg := loadConfig()
	fmt.Printf("%-14s %-30s %-7s %-9s %s\n", "ID", "TOOL", "METHOD", "FOUND", "INSTALLED")
	for _, it := range allIntegrations() {
		found := "-"
		if it.detect() {
			found = "yes"
		}
		inst := "-"
		if it.installed() {
			inst = "yes"
			if cfg.Integrations[it.id].MCP {
				inst += " (+mcp)"
			}
		}
		fmt.Printf("%-14s %-30s %-7s %-9s %s\n", it.id, it.label, it.method, found, inst)
	}
	fmt.Println("\nAny other MCP client: `vibetime mcp-config` prints a server entry to paste.")
	return nil
}

func cmdMCPConfig(args []string) error {
	fs := flag.NewFlagSet("mcp-config", flag.ExitOnError)
	agent := fs.String("agent", "", "agent id to report (default: detected from the MCP client)")
	_ = fs.Parse(args)
	bin := stableBin()
	if !exists(bin) {
		bin, _ = os.Executable()
	}
	argsL := []any{"mcp"}
	if *agent != "" {
		argsL = append(argsL, "--agent", *agent)
	}
	fmt.Print(string(marshalOrdered(obj("mcpServers", obj("vibetime", obj("command", bin, "args", argsL))))))
	return nil
}

func isTerminal(f *os.File) bool {
	st, err := f.Stat()
	return err == nil && st.Mode()&os.ModeCharDevice != 0
}

func tr(cfg *Config, en, ru string) string {
	if cfg.lang() == "ru" {
		return ru
	}
	return en
}

func without(list []string, s string) []string {
	out := list[:0:0]
	for _, x := range list {
		if x != s {
			out = append(out, x)
		}
	}
	return out
}

func countTrue(m map[string]bool) int {
	n := 0
	for _, v := range m {
		if v {
			n++
		}
	}
	return n
}

// pickIntegrations: a checkbox list driven by numbers (works in any console, no raw mode).
func pickIntegrations(r *bufio.Reader, cfg *Config, cands []*integration, chosen map[string]bool) {
	for {
		fmt.Println()
		fmt.Println(tr(cfg, "Found AI tools — choose where to install vibetime:", "Найдены AI-агенты — выбери, куда ставить vibetime:"))
		for i, it := range cands {
			box := "[ ]"
			if chosen[it.id] {
				box = "[x]"
			}
			state := ""
			if _, tracked := cfg.Integrations[it.id]; tracked || it.installed() {
				state = tr(cfg, "installed", "уже стоит")
				if !chosen[it.id] {
					state = tr(cfg, "installed, will be removed", "стоит, будет удалено")
				}
			}
			fmt.Printf("  %3d %s %-30s %-7s %s\n", i+1, box, it.label, it.method, state)
		}
		fmt.Print(tr(cfg, "Numbers toggle (1 3 5-7), a = all, n = none, Enter = done: ",
			"Номера переключают (1 3 5-7), a — все, n — ни одного, Enter — готово: "))
		line, _ := r.ReadString('\n')
		line = strings.ToLower(strings.TrimSpace(line))
		if line == "" {
			return
		}
		switch line {
		case "a", "all", "все", "ф":
			for _, it := range cands {
				chosen[it.id] = true
			}
			continue
		case "n", "none", "т", "0":
			for _, it := range cands {
				chosen[it.id] = false
			}
			continue
		}
		for _, tok := range strings.FieldsFunc(line, func(c rune) bool { return c == ',' || c == ' ' || c == ';' }) {
			lo, hi := tok, tok
			if i := strings.Index(tok, "-"); i > 0 {
				lo, hi = tok[:i], tok[i+1:]
			}
			a, e1 := strconv.Atoi(lo)
			b, e2 := strconv.Atoi(hi)
			if e1 != nil || e2 != nil {
				for _, it := range cands { // an id works too: "cursor"
					if it.id == tok {
						chosen[it.id] = !chosen[it.id]
					}
				}
				continue
			}
			for n := max(1, a); n <= min(b, len(cands)); n++ {
				id := cands[n-1].id
				chosen[id] = !chosen[id]
			}
		}
	}
}
