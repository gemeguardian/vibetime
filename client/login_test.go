package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

// fakeAuthServer imitates the device-flow and enroll endpoints of the server.
func fakeAuthServer(t *testing.T, pending int) *httptest.Server {
	polls := 0
	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/device/code", func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"device_code": "vtc_x", "user_code": "ABCD-EFGH",
			"verification_uri": "http://x/activate", "expires_in": 600, "interval": 1})
	})
	mux.HandleFunc("/api/v1/device/token", func(w http.ResponseWriter, r *http.Request) {
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["device_code"] != "vtc_x" {
			w.WriteHeader(400)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": "invalid_grant"})
			return
		}
		polls++
		if polls <= pending {
			w.WriteHeader(400)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": "authorization_pending"})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]string{"access_token": "vtd_new", "user": "alice"})
	})
	mux.HandleFunc("/api/v1/device/enroll", func(w http.ResponseWriter, r *http.Request) {
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["code"] != "vte_good" || body["machine"] == "" {
			w.WriteHeader(401)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]string{"access_token": "vtd_enrolled", "user": "bob"})
	})
	return httptest.NewServer(mux)
}

func TestDeviceLogin(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	sleeps := 0
	pollSleep = func(time.Duration) { sleeps++ }
	defer func() { pollSleep = time.Sleep }()
	srv := fakeAuthServer(t, 2)
	defer srv.Close()
	cfg := &Config{ServerURL: srv.URL, Machine: "m1", Lang: "en"}
	if err := deviceLogin(cfg, false); err != nil {
		t.Fatal(err)
	}
	if cfg.APIKey != "vtd_new" || cfg.Account != "alice" || sleeps != 3 {
		t.Fatalf("got key=%q account=%q sleeps=%d", cfg.APIKey, cfg.Account, sleeps)
	}
}

func TestEnroll(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	srv := fakeAuthServer(t, 0)
	defer srv.Close()
	cfg := &Config{ServerURL: srv.URL, Machine: "m1", Lang: "en"}
	if err := enroll(cfg, "vte_bad"); err == nil {
		t.Fatal("bad code accepted")
	}
	if err := enroll(cfg, "vte_good"); err != nil {
		t.Fatal(err)
	}
	if cfg.APIKey != "vtd_enrolled" || cfg.Account != "bob" {
		t.Fatalf("got key=%q account=%q", cfg.APIKey, cfg.Account)
	}
}

func TestNormServer(t *testing.T) {
	for in, want := range map[string]string{"vibe.example.com/": "https://vibe.example.com", " http://h:1 ": "http://h:1", "": ""} {
		if got := normServer(in); got != want {
			t.Errorf("normServer(%q) = %q, want %q", in, got, want)
		}
	}
}
