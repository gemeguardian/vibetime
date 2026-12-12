// vibetime client: one small binary that plugs into every AI coding tool.
//
//	vibetime setup                 connect to the server and install into all detected tools
//	vibetime hook <agent> ...      called by agent hooks (Claude Code, Codex, Cursor, Gemini, ...)
//	vibetime ingest                JSONL events from plugins (OpenCode & co.)
//	vibetime mcp                   MCP server (activity tracking for hook-less tools)
package main

import (
	"fmt"
	"os"
	"strings"
)

// Version is overridden at build time: -ldflags "-X main.Version=..."
var Version = "0.2.0-dev"

const usage = `vibetime — WakaTime for vibecoders (client %s)

Usage:
  vibetime setup [--server URL] [--key KEY] [--only a,b] [--skip a,b] [--yes] [--dry-run]
                             connect and install into every detected AI coding tool
                             (no key: sign in in the browser; --key also takes an install code vte_...)
  vibetime login [--server URL] [--key vte_...] [--no-browser]
                             link this machine to your account (confirm a code in the browser)
  vibetime logout            revoke this machine's token
  vibetime status            show server, queue and integrations (doctor)
  vibetime today             today's vibecoding time
  vibetime stats [--range R] [--json]
                             stats for a range: today, yesterday, last_7_days, this_month, all_time ...
  vibetime integrations      list supported tools and how they are tracked
  vibetime uninstall [--only a,b] [--purge]
                             remove vibetime from tools (and ~/.vibetime with --purge)
  vibetime update            download the latest client from your server
  vibetime mcp-config        print an MCP server snippet for any other MCP client
  vibetime heartbeat --agent A [--file F] [--cwd D] [--type T]
                             send activity manually (scripts, other tools)
  vibetime version

Internal (called by the tools themselves):
  vibetime hook <agent> --event <Event>   reads the hook payload on stdin
  vibetime ingest [--agent A]             reads JSONL events on stdin
  vibetime duo-ingest --session ID        pulls a finished GitLab Duo session (archive or duo export)
  vibetime duo-watch --session ID         tails a running Duo session's local archive (detached)
  vibetime mcp [--agent A] [--track|--no-track]
  vibetime flush [--now]
`

func main() {
	if len(os.Args) < 2 {
		fmt.Printf(usage, Version)
		os.Exit(0)
	}
	cmd, args := os.Args[1], os.Args[2:]
	var err error
	switch cmd {
	case "hook":
		err = cmdHook(args)
	case "ingest":
		err = cmdIngest(args)
	case "duo-ingest", "ingest-duo":
		err = cmdDuoIngest(args)
	case "duo-watch":
		err = cmdDuoWatch(args)
	case "flush":
		err = cmdFlush(args)
	case "mcp":
		err = cmdMCP(args)
	case "setup", "install":
		err = cmdSetup(args)
	case "login":
		err = cmdLogin(args)
	case "logout":
		err = cmdLogout(args)
	case "uninstall":
		err = cmdUninstall(args)
	case "status", "doctor":
		err = cmdStatus(args)
	case "integrations", "agents":
		err = cmdIntegrations(args)
	case "today":
		err = cmdStats(append([]string{"--range", "today"}, args...))
	case "stats":
		err = cmdStats(args)
	case "heartbeat":
		err = cmdHeartbeat(args)
	case "update":
		err = cmdUpdate(args)
	case "mcp-config":
		err = cmdMCPConfig(args)
	case "version", "--version", "-v":
		fmt.Println("vibetime", Version)
	case "help", "--help", "-h":
		fmt.Printf(usage, Version)
	default:
		fmt.Fprintf(os.Stderr, "unknown command %q\n\n", cmd)
		fmt.Printf(usage, Version)
		os.Exit(2)
	}
	if err != nil {
		if cmd == "hook" {
			// never break the host tool: log and exit 0
			logError("hook: " + err.Error())
			os.Exit(0)
		}
		fmt.Fprintln(os.Stderr, "vibetime:", strings.TrimSpace(err.Error()))
		os.Exit(1)
	}
}
