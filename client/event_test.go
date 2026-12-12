package main

import (
	"compress/gzip"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// Exercise actual CLI sign-in, persistence and flush, including a downgrade
// between two sends. An opt-in is valid only at the server that advertised it.
func TestEventUploadNegotiation(t *testing.T) {
	t.Setenv("VIBETIME_HOME", filepath.Join(t.TempDir(), "home[1]"))
	t.Setenv("VIBETIME_SERVER", "")
	t.Setenv("VIBETIME_KEY", "")
	var encodings []string
	var uploadIDs []string
	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/ping", func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, `{"ok":true,"event_gzip":true}`)
	})
	mux.HandleFunc("/api/v1/events", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.Header.Get("Content-Type") != "application/json" {
			t.Error("expected a JSON event POST")
		}
		encoding := r.Header.Get("Content-Encoding")
		encodings = append(encodings, encoding)
		var body io.Reader = r.Body
		if encoding == "gzip" {
			z, err := gzip.NewReader(body)
			if err != nil {
				t.Error(err)
				return
			}
			defer z.Close()
			body = z
		}
		var batch struct {
			Events []Event `json:"events"`
		}
		if err := json.NewDecoder(body).Decode(&batch); err != nil || len(batch.Events) != 1 {
			t.Errorf("bad batch: %v (%d)", err, len(batch.Events))
			return
		}
		e := batch.Events[0]
		if e.ToolInput != nil || e.Command != "" || e.Title != "" || len(e.Files) != 1 || e.Files[0].Path != "file.go" {
			t.Error("privacy filters did not survive queue and transport")
		}
		uploadIDs = append(uploadIDs, e.ID)
		if len(encodings) == 3 {
			w.WriteHeader(http.StatusUnsupportedMediaType)
		}
	})
	srv := httptest.NewServer(mux)
	defer srv.Close()
	queue := func(cfg *Config, id string, size int) {
		t.Helper()
		cfg.HideFileNames, cfg.NoCommands, cfg.NoTitles = true, true, true
		e := Event{ID: id, TS: 123, Agent: "test", Type: "tool", Title: "private title", Command: "example", ToolInput: json.RawMessage(`{"private":true}`), Files: []FileRef{{Path: "/foo/bar.go"}}, Session: strings.Repeat("a", size)}
		if err := enqueue(cfg, []Event{e}); err != nil {
			t.Fatal(err)
		}
	}
	send := func() {
		t.Helper()
		if err := cmdFlush([]string{"--now"}); err != nil {
			t.Fatal(err)
		}
		if n := queuedEvents(); n != 0 {
			t.Fatalf("still queued: %d", n)
		}
	}
	cfg := &Config{ServerURL: srv.URL, APIKey: "local"}
	if err := cfg.save(); err != nil {
		t.Fatal(err)
	}
	queue(cfg, "old", 5000)
	send() // unknown capability
	if err := cmdLogin([]string{"--server", srv.URL, "--key", "local"}); err != nil {
		t.Fatal(err)
	}
	data := []byte(strings.Repeat("v", 5000))
	if _, compressed := (&Config{ServerURL: srv.URL + "/other"}).encodeEvents(data); compressed {
		t.Fatal("used another server's capability")
	}
	queue(cfg, "tiny", 10)
	send()
	queue(cfg, "large", 5000)
	if err := cmdFlush([]string{"--now"}); err == nil || queuedEvents() != 1 {
		t.Fatal("downgrade must retain the batch")
	}
	send()
	if !reflect.DeepEqual(encodings, []string{"", "", "gzip", ""}) || !reflect.DeepEqual(uploadIDs, []string{"old", "tiny", "large", "large"}) {
		t.Fatalf("encodings=%q IDs=%q", encodings, uploadIDs)
	}
}

func TestQueueBoundariesAndRetry(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	var sizes []int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var batch struct {
			Events []Event `json:"events"`
		}
		if err := json.NewDecoder(r.Body).Decode(&batch); err != nil {
			t.Error(err)
		}
		for _, e := range batch.Events {
			if e.ID == "" || e.TS == 0 {
				t.Error("missing id or timestamp")
				break
			}
		}
		sizes = append(sizes, len(batch.Events))
		if len(sizes) == 1 {
			w.WriteHeader(429)
		}
	}))
	defer srv.Close()
	cfg := &Config{ServerURL: srv.URL, APIKey: "local"}
	for _, n := range []int{maxBatch - 1, 2} {
		if err := enqueue(cfg, make([]Event, n)); err != nil {
			t.Fatal(err)
		}
	}
	if n, err := flush(cfg); err == nil || n != 0 || queuedEvents() != maxBatch+1 {
		t.Fatalf("429: %d %v", n, err)
	}
	if n, err := flush(cfg); err != nil || n != maxBatch+1 || queuedEvents() != 0 {
		t.Fatalf("retry: %d %v", n, err)
	}
	if !reflect.DeepEqual(sizes, []int{maxBatch - 1, maxBatch - 1, 2}) {
		t.Fatalf("batch size sequence %v", sizes)
	}
}

func TestQueueReadFailureKeepsFile(t *testing.T) {
	t.Setenv("VIBETIME_HOME", t.TempDir())
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(200) }))
	defer srv.Close()
	cfg := &Config{ServerURL: srv.URL, APIKey: "local"}
	if err := enqueue(cfg, []Event{{Type: "tool"}}); err != nil {
		t.Fatal(err)
	}
	file := queueFiles()[0]
	if err := os.WriteFile(file, []byte("{}\n"+strings.Repeat("x", 4<<20)), 0600); err != nil {
		t.Fatal(err)
	}
	if err := enqueue(cfg, make([]Event, maxBatch+1)); err != nil {
		t.Fatal(err)
	}
	if n := len(queueFiles()); n != 3 {
		t.Fatalf("expected 3 files, got %d", n)
	}
	if n, err := flush(cfg); n != maxBatch+1 || err == nil || !strings.Contains(err.Error(), "token too long") {
		t.Fatalf("expected a read error after delivering healthy batches, got %d sent, %v", n, err)
	}
	if _, err := os.Stat(file); err != nil {
		t.Fatal(err)
	}
}
