package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

// Process helpers: who started this hook / MCP server.

// procInfo returns the parent pid and executable name of pid (Linux /proc, ps elsewhere).
func procInfo(pid int) (ppid int, name string) {
	if pid <= 1 {
		return 0, ""
	}
	switch runtime.GOOS {
	case "linux":
		b, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
		if err != nil {
			return 0, ""
		}
		s := string(b)
		l, r := strings.IndexByte(s, '('), strings.LastIndexByte(s, ')')
		if l < 0 || r < l {
			return 0, ""
		}
		name = s[l+1 : r]
		if f := strings.Fields(s[r+1:]); len(f) > 1 {
			ppid, _ = strconv.Atoi(f[1])
		}
		if exe, err := os.Readlink(fmt.Sprintf("/proc/%d/exe", pid)); err == nil {
			name = filepath.Base(exe) + " " + name
		}
		return ppid, name
	case "windows":
		return 0, ""
	}
	out, err := exec.Command("ps", "-o", "ppid=,comm=", "-p", strconv.Itoa(pid)).Output()
	if err != nil {
		return 0, ""
	}
	f := strings.Fields(strings.TrimSpace(string(out)))
	if len(f) < 2 {
		return 0, ""
	}
	ppid, _ = strconv.Atoi(f[0])
	return ppid, filepath.Base(strings.Join(f[1:], " "))
}

var shellNames = []string{"sh", "bash", "zsh", "dash", "fish", "ksh", "cmd.exe", "powershell", "pwsh", "env", "timeout", "nohup"}

func isShell(name string) bool {
	for _, w := range strings.Fields(name) {
		for _, s := range shellNames {
			if w == s || strings.TrimSuffix(w, ".exe") == s {
				return true
			}
		}
	}
	return false
}

// agentProcess walks up from our parent past wrapper shells to the agent process.
func agentProcess() (pid int, name string) {
	pid = os.Getppid()
	for i := 0; i < 4 && pid > 1; i++ {
		ppid, n := procInfo(pid)
		if n == "" {
			return pid, ""
		}
		if !isShell(n) || ppid <= 1 {
			return pid, n
		}
		pid = ppid
	}
	return pid, ""
}

// hostSession is a stable session key for agents whose hooks carry no session id.
func hostSession(fallback string) string {
	if pid, name := agentProcess(); pid > 1 && name != "" {
		return "pid-" + strconv.Itoa(pid)
	}
	if fallback != "" {
		return fallback
	}
	return "default"
}

// ancestorNamed reports whether one of the first few ancestors' names contains sub.
func ancestorNamed(names ...string) bool {
	pid := os.Getppid()
	for i := 0; i < 5 && pid > 1; i++ {
		ppid, n := procInfo(pid)
		name := strings.ToLower(n)
		for _, sub := range names {
			if strings.Contains(name, sub) {
				return true
			}
		}
		pid = ppid
	}
	return false
}

// editorHost: the hook was started from a VS Code (or fork) extension host. The
// integrated terminal strips these variables, so Copilot CLI inside it is not affected.
func editorHost() bool {
	if host := os.Getenv("VIBETIME_AGENT_HOST"); host != "" {
		return host == "vscode"
	}
	if os.Getenv("VSCODE_CRASH_REPORTER_PROCESS_TYPE") == "extensionHost" {
		return true
	}
	for _, k := range []string{"VSCODE_ESM_ENTRYPOINT", "VSCODE_AMD_ENTRYPOINT"} {
		if strings.Contains(os.Getenv(k), "extensionHost") {
			return true
		}
	}
	return os.Getenv("ELECTRON_RUN_AS_NODE") != "" && os.Getenv("VSCODE_PID") != "" && os.Getenv("TERM_PROGRAM") != "vscode"
}

// jetbrainsHost: started (indirectly) by a JetBrains IDE.
func jetbrainsHost() bool {
	// procInfo can launch ps. Walk the tree once, not once per IDE.
	return ancestorNamed("idea", "pycharm", "webstorm", "goland", "clion", "rider", "phpstorm", "rubymine", "studio")
}
