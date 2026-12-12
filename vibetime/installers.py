"""One-line client installers served at /install.sh and /install.ps1."""
from __future__ import annotations

import re

INSTALL_SH = r"""#!/bin/sh
# vibetime client installer (Linux / macOS)
#   curl -fsSL __SERVER__/install.sh | sh                  (sign in in the browser)
#   curl -fsSL __SERVER__/install.sh | sh -s -- --key vte_...   (one-time install code from the account page)
# Extra arguments go to `vibetime setup` (--only claude-code,opencode  --skip cursor  --yes ...).
set -eu
SERVER="__SERVER__"
KEY="__KEY__"

os=$(uname -s | tr '[:upper:]' '[:lower:]')
case "$os" in
  linux|darwin) ;;
  *) echo "vibetime: unsupported OS '$os' (on Windows use install.ps1)" >&2; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "vibetime: unsupported CPU '$(uname -m)'" >&2; exit 1 ;;
esac

dir="${VIBETIME_HOME:-$HOME/.vibetime}/bin"
mkdir -p "$dir"
tmp="$dir/vibetime.download.$$"
trap 'rm -f "$tmp"' EXIT
url="$SERVER/download/$os/$arch"
echo "vibetime: downloading $url"
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$url" -o "$tmp"
elif command -v wget >/dev/null 2>&1; then
  wget -qO "$tmp" "$url"
else
  echo "vibetime: need curl or wget" >&2; exit 1
fi
chmod 755 "$tmp"
mv -f "$tmp" "$dir/vibetime"
trap - EXIT

if [ -n "$KEY" ]; then
  exec "$dir/vibetime" setup --server "$SERVER" --key "$KEY" "$@"
fi
exec "$dir/vibetime" setup --server "$SERVER" "$@"
"""

INSTALL_PS1 = r"""# vibetime client installer (Windows PowerShell)
#   irm __SERVER__/install.ps1 | iex                         (sign in in the browser)
#   $env:VIBETIME_KEY = 'vte_...'; irm __SERVER__/install.ps1 | iex   (install code from the account page)
$ErrorActionPreference = 'Stop'
$Server = '__SERVER__'
$Key = '__KEY__'
if (-not $Key) { $Key = $env:VIBETIME_KEY }
$arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
$home_ = if ($env:VIBETIME_HOME) { $env:VIBETIME_HOME } else { Join-Path $env:USERPROFILE '.vibetime' }
$dir = Join-Path $home_ 'bin'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$exe = Join-Path $dir 'vibetime.exe'
$tmp = "$exe.download"
Write-Host "vibetime: downloading $Server/download/windows/$arch"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -UseBasicParsing -Uri "$Server/download/windows/$arch" -OutFile $tmp
if (Test-Path $exe) { Remove-Item -Force $exe -ErrorAction SilentlyContinue }
if (Test-Path $exe) {
  Get-ChildItem -Path $dir -Filter 'vibetime.exe.old*' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
  try { Rename-Item -Force $exe 'vibetime.exe.old' -ErrorAction Stop }
  catch { Rename-Item -Force $exe ("vibetime.exe.old-" + [DateTime]::Now.Ticks) }
}
Move-Item -Force $tmp $exe
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not (($userPath -split ';') -contains $dir)) {
  [Environment]::SetEnvironmentVariable('Path', ((@($userPath, $dir) | Where-Object { $_ }) -join ';'), 'User')
  $env:Path = "$env:Path;$dir"
}
$argv = @('setup', '--server', $Server)
if ($Key) { $argv += @('--key', $Key) }
if ($env:VIBETIME_ARGS) { $argv += $env:VIBETIME_ARGS.Split(' ') }
& $exe @argv
"""

_SAFE_KEY = re.compile(r"^[A-Za-z0-9_\-.~]{8,200}$")
_SAFE_URL = re.compile(r"^https?://[A-Za-z0-9.\-:\[\]]+(/[A-Za-z0-9._~\-/]*)?$")


def install_commands(base: str, key: str | None = None) -> dict[str, str]:
    """Keep commands shown by the website, enrollment API and server CLI in sync."""
    unix = f"curl -fsSL {base}/install.sh | sh"
    windows = f"irm {base}/install.ps1 | iex"
    if key:
        unix += f" -s -- --key {key}"
        windows = f"$env:VIBETIME_KEY='{key}'; {windows}"
    return {"unix": unix, "windows": windows}


def render_installer(template: str, server: str, key: str | None = None) -> str:
    server = server.rstrip("/")
    if not _SAFE_URL.match(server):
        raise ValueError("bad server URL for the installer")
    key = key if key and _SAFE_KEY.match(key) else ""
    return template.replace("__SERVER__", server).replace("__KEY__", key)
