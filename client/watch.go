package main

import (
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/fsnotify/fsnotify"
)

// Recursive workspace watcher for MCP-only tools: every file the agent writes becomes
// an activity event (debounced per file).

var ignoredDirs = map[string]bool{".git": true, ".hg": true, ".svn": true, "node_modules": true,
	".venv": true, "venv": true, "env": true, "__pycache__": true, "dist": true, "build": true,
	"target": true, ".next": true, ".nuxt": true, ".svelte-kit": true, ".cache": true, ".idea": true,
	".gradle": true, "out": true, "coverage": true, ".turbo": true, ".mypy_cache": true,
	".pytest_cache": true, ".tox": true, "vendor": true, "obj": true, ".terraform": true,
	".dart_tool": true, "Pods": true, "DerivedData": true, ".parcel-cache": true, ".vibetime": true,
	".expo": true, ".angular": true, "bower_components": true, ".bundle": true, "logs": true}

const maxWatchedDirs = 4000
const fileDebounce = 30 * time.Second

type watcher struct {
	w      *fsnotify.Watcher
	mu     sync.Mutex
	roots  map[string]bool
	n      int
	last   map[string]time.Time
	onFile func(path string)
	done   chan struct{}
}

func newWatcher(onFile func(string)) (*watcher, error) {
	fw, err := fsnotify.NewWatcher()
	if err != nil {
		return nil, err
	}
	w := &watcher{w: fw, roots: map[string]bool{}, last: map[string]time.Time{}, onFile: onFile, done: make(chan struct{})}
	go w.loop()
	return w, nil
}

// watchable refuses roots that are far too broad (/, $HOME, /root, /opt ...).
func watchable(dir string) bool {
	if dir == "" || !isDir(dir) {
		return false
	}
	d := filepath.Clean(dir)
	return d != filepath.Clean(homeDir()) && !isContainer(filepath.ToSlash(d))
}

func (w *watcher) setRoots(dirs []string) {
	for _, d := range dirs {
		d = filepath.Clean(d)
		w.mu.Lock()
		seen := w.roots[d]
		w.roots[d] = true
		w.mu.Unlock()
		if seen || !watchable(d) {
			continue
		}
		go w.addRecursive(d)
	}
}

func (w *watcher) addRecursive(root string) {
	_ = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil || !d.IsDir() {
			return nil
		}
		if p != root && (ignoredDirs[d.Name()] || strings.HasPrefix(d.Name(), ".") && d.Name() != ".github") {
			return filepath.SkipDir
		}
		w.mu.Lock()
		full := w.n >= maxWatchedDirs
		if !full {
			w.n++
		}
		w.mu.Unlock()
		if full {
			return filepath.SkipAll
		}
		_ = w.w.Add(p)
		return nil
	})
}

func ignoredFile(p string) bool {
	base := filepath.Base(p)
	if strings.HasSuffix(base, "~") || strings.HasPrefix(base, ".#") || base == "4913" || base == ".DS_Store" {
		return true
	}
	switch strings.ToLower(filepath.Ext(base)) {
	case ".swp", ".swx", ".tmp", ".log", ".lock", ".pyc", ".o", ".class", ".crdownload", ".part":
		return true
	}
	for _, part := range strings.Split(filepath.ToSlash(p), "/") {
		if ignoredDirs[part] {
			return true
		}
	}
	return false
}

func (w *watcher) loop() {
	for {
		select {
		case <-w.done:
			return
		case ev, ok := <-w.w.Events:
			if !ok {
				return
			}
			if ev.Op&(fsnotify.Write|fsnotify.Create|fsnotify.Rename|fsnotify.Remove) == 0 {
				continue
			}
			if ev.Op&fsnotify.Create != 0 {
				if st, err := os.Stat(ev.Name); err == nil && st.IsDir() {
					if !ignoredDirs[filepath.Base(ev.Name)] {
						go w.addRecursive(ev.Name)
					}
					continue
				}
			}
			if ignoredFile(ev.Name) {
				continue
			}
			now := time.Now()
			w.mu.Lock()
			last := w.last[ev.Name]
			fire := now.Sub(last) > fileDebounce
			if fire {
				w.last[ev.Name] = now
			}
			if len(w.last) > 5000 {
				w.last = map[string]time.Time{}
			}
			w.mu.Unlock()
			if fire {
				w.onFile(ev.Name)
			}
		case <-w.w.Errors:
		}
	}
}

func (w *watcher) close() {
	close(w.done)
	_ = w.w.Close()
}
