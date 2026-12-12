package main

// Account sign-in: `vibetime login` (device flow: confirm a code in the browser) and one-time install
// codes (vte_...) from the account page; both give this machine its own revocable token.

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

const enrollPrefix = "vte_"

// pollSleep is replaced in tests.
var pollSleep = time.Sleep

type deviceStart struct {
	DeviceCode      string `json:"device_code"`
	UserCode        string `json:"user_code"`
	VerificationURI string `json:"verification_uri"`
	Complete        string `json:"verification_uri_complete"`
	ExpiresIn       int    `json:"expires_in"`
	Interval        int    `json:"interval"`
}

type tokenResp struct {
	AccessToken string `json:"access_token"`
	User        string `json:"user"`
	Error       string `json:"error"`
	Detail      string `json:"detail"`
}

func deviceInfo(cfg *Config) map[string]string {
	return map[string]string{"machine": cfg.machine(), "os": runtime.GOOS, "version": Version}
}

// apiPost sends JSON (with the token when auth is set) and decodes the JSON answer into out.
func apiPost(cfg *Config, path string, body any, auth bool, out any) (int, error) {
	b, _ := json.Marshal(body)
	req, err := http.NewRequest("POST", cfg.ServerURL+path, bytes.NewReader(b))
	if err != nil {
		return 0, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", userAgent())
	if auth {
		req.Header.Set("Authorization", "Bearer "+cfg.APIKey)
	}
	resp, err := httpClient.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if out != nil && len(data) > 0 {
		_ = json.Unmarshal(data, out)
	}
	return resp.StatusCode, nil
}

// enroll trades a one-time install code for this machine's own token.
func enroll(cfg *Config, code string) error {
	body := deviceInfo(cfg)
	body["code"] = code
	var token tokenResp
	status, err := apiPost(cfg, "/api/v1/device/enroll", body, false, &token)
	if err != nil {
		return fmt.Errorf("cannot reach %s: %v", cfg.ServerURL, err)
	}
	if status != 200 || token.AccessToken == "" {
		if status == 401 {
			return errors.New(tr(cfg, "the install code is wrong, used or expired: get a new one on the account page or run `vibetime login`",
				"код установки неверный, уже использован или устарел: возьми новый на странице аккаунта или выполни `vibetime login`"))
		}
		return fmt.Errorf("server returned %d %s", status, token.Detail)
	}
	cfg.APIKey, cfg.Account = token.AccessToken, token.User
	return nil
}

func openBrowser(url string) bool {
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "darwin":
		cmd = exec.Command("open", url)
	case "windows":
		cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", url)
	default:
		if os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == "" {
			return false
		}
		cmd = exec.Command("xdg-open", url)
	}
	cmd.Stdout, cmd.Stderr = nil, nil
	return cmd.Start() == nil
}

// deviceLogin runs the device flow: show a code, the user confirms it at /activate, the token arrives.
func deviceLogin(cfg *Config, browser bool) error {
	var ds deviceStart
	status, err := apiPost(cfg, "/api/v1/device/code", deviceInfo(cfg), false, &ds)
	if err != nil {
		return fmt.Errorf("cannot reach %s: %v", cfg.ServerURL, err)
	}
	if status == 404 {
		return errors.New(tr(cfg, "this server has no accounts yet: use `vibetime setup --key KEY`",
			"на этом сервере ещё нет аккаунтов: используй `vibetime setup --key KEY`"))
	}
	if status != 200 || ds.DeviceCode == "" {
		return fmt.Errorf("server returned %d", status)
	}
	link := ds.Complete
	if link == "" {
		link = ds.VerificationURI
	}
	fmt.Println()
	fmt.Println(tr(cfg, "Sign in to link this machine to your account:", "Войди, чтобы привязать эту машину к аккаунту:"))
	fmt.Printf("\n    %s\n\n", link)
	fmt.Printf("%s  %s\n\n", tr(cfg, "Code:", "Код:"), ds.UserCode)
	if browser && openBrowser(link) {
		fmt.Println(tr(cfg, "(opened in the browser)", "(открыто в браузере)"))
	}
	fmt.Println(tr(cfg, "Waiting for confirmation… (Ctrl+C to cancel)", "Жду подтверждения… (Ctrl+C — отмена)"))
	interval := ds.Interval
	if interval < 1 {
		interval = 5
	}
	expires := ds.ExpiresIn
	if expires <= 0 {
		expires = 900
	}
	deadline := time.Now().Add(time.Duration(expires) * time.Second)
	for time.Now().Before(deadline) {
		pollSleep(time.Duration(interval) * time.Second)
		var token tokenResp
		status, err := apiPost(cfg, "/api/v1/device/token", map[string]string{"device_code": ds.DeviceCode}, false, &token)
		if err != nil {
			continue // flaky network: keep polling until the code expires
		}
		if status == 200 && token.AccessToken != "" {
			cfg.APIKey, cfg.Account = token.AccessToken, token.User
			return nil
		}
		switch token.Error {
		case "authorization_pending":
		case "slow_down":
			interval += 5
		case "access_denied":
			return errors.New(tr(cfg, "sign-in was cancelled in the browser", "вход отменён в браузере"))
		case "expired_token":
			return errors.New(tr(cfg, "the code expired: run `vibetime login` again", "код устарел: запусти `vibetime login` ещё раз"))
		default:
			if status == 429 {
				interval += 5
				continue
			}
			return fmt.Errorf("sign-in failed (%d %s)", status, token.Error)
		}
	}
	return errors.New(tr(cfg, "the code expired: run `vibetime login` again", "код устарел: запусти `vibetime login` ещё раз"))
}

func cmdLogin(args []string) error {
	fs := flag.NewFlagSet("login", flag.ExitOnError)
	server := fs.String("server", "", "vibetime server URL")
	machine := fs.String("machine", "", "machine name shown in stats (default: hostname)")
	key := fs.String("key", "", "one-time install code (vte_...) or API key instead of the browser")
	noBrowser := fs.Bool("no-browser", false, "do not open the browser, just print the link")
	_ = fs.Parse(args)
	cfg := loadConfig()
	if *server != "" {
		cfg.ServerURL = normServer(*server)
	}
	if *machine != "" {
		cfg.Machine = *machine
	}
	if cfg.ServerURL == "" {
		cfg.ServerURL = normServer(ask(ttyReader(), "vibetime server URL", ""))
	}
	if cfg.ServerURL == "" {
		return errors.New("server URL is required: vibetime login --server URL")
	}
	old := cfg.APIKey
	var err error
	switch k := strings.TrimSpace(*key); {
	case strings.HasPrefix(k, enrollPrefix):
		err = enroll(cfg, k)
	case k != "":
		cfg.APIKey = k
	default:
		err = deviceLogin(cfg, !*noBrowser)
	}
	if err != nil {
		return err
	}
	var pr pingResp
	if err := apiGet(cfg, "/api/v1/ping", &pr); err != nil {
		return fmt.Errorf("cannot reach %s: %v", cfg.ServerURL, err)
	}
	cfg.Account = pr.User
	if err := cfg.save(); err != nil {
		return err
	}
	cfg.setEventGzip(pr.EventGzip)
	if strings.HasPrefix(old, "vtd_") && old != cfg.APIKey { // the previous device token is not needed anymore
		prev := *cfg
		prev.APIKey = old
		_, _ = apiPost(&prev, "/api/v1/device/logout", map[string]string{}, true, nil)
	}
	fmt.Printf("✓ %s %s (%s), %s %q\n", tr(cfg, "signed in as", "вход выполнен:"), pr.User, cfg.ServerURL,
		tr(cfg, "machine", "машина"), cfg.machine())
	if len(cfg.Integrations) == 0 {
		fmt.Println(tr(cfg, "Next: `vibetime setup` installs tracking into your AI tools.",
			"Дальше: `vibetime setup` подключит учёт в твоих AI-инструментах."))
	}
	if len(queueFiles()) > 0 {
		maybeSpawnFlush(true)
	}
	return nil
}

func cmdLogout(args []string) error {
	cfg := loadConfig()
	if cfg.APIKey == "" {
		fmt.Println(tr(cfg, "not signed in", "вход не выполнен"))
		return nil
	}
	if strings.HasPrefix(cfg.APIKey, "vtd_") && cfg.ServerURL != "" {
		if status, err := apiPost(cfg, "/api/v1/device/logout", map[string]string{}, true, nil); err != nil || status >= 500 {
			fmt.Fprintln(os.Stderr, tr(cfg, "warning: the server did not confirm; revoke the device on the account page",
				"внимание: сервер не подтвердил выход — отключи машину на странице аккаунта"))
		}
	}
	cfg.APIKey, cfg.Account = "", ""
	if err := cfg.save(); err != nil {
		return err
	}
	fmt.Println(tr(cfg, "✓ signed out; activity is queued locally until `vibetime login`",
		"✓ выход выполнен; активность копится локально до `vibetime login`"))
	return nil
}

func normServer(s string) string {
	s = strings.TrimRight(strings.TrimSpace(s), "/")
	if s != "" && !strings.HasPrefix(s, "http://") && !strings.HasPrefix(s, "https://") {
		s = "https://" + s
	}
	return s
}
