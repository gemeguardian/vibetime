//go:build windows

package main

import (
	"os/exec"
	"strings"
)

// purgeDir: the running vibetime.exe can't delete itself, so a detached PowerShell waits for
// us to exit, drops ~/.vibetime/bin from the user PATH (set by install.ps1) and removes the dir.
func purgeDir(dir string) error {
	q := "'" + strings.ReplaceAll(dir, "'", "''") + "'"
	ps := `Start-Sleep -Seconds 2; $d = ` + q + `; $b = Join-Path $d 'bin'; ` +
		`$p = [Environment]::GetEnvironmentVariable('Path', 'User'); ` +
		`if ($p) { $n = ($p -split ';' | Where-Object { $_ -and $_.TrimEnd('\') -ne $b }) -join ';'; ` +
		`if ($n -ne $p) { [Environment]::SetEnvironmentVariable('Path', $n, 'User') } }; ` +
		`Remove-Item -Recurse -Force -LiteralPath $d -ErrorAction SilentlyContinue`
	cmd := exec.Command("powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps)
	detach(cmd)
	return cmd.Start()
}
