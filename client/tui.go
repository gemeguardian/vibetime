package main

import (
	"fmt"
	"os"
	"runtime"
	"strings"

	"golang.org/x/term"
)

// ttyFile: the controlling terminal for input (stdin, or /dev/tty / CONIN$ under `curl | sh`).
func ttyFile() *os.File {
	if isTerminal(os.Stdin) {
		return os.Stdin
	}
	name := "/dev/tty"
	if runtime.GOOS == "windows" {
		name = "CONIN$"
	}
	if f, err := os.OpenFile(name, os.O_RDWR, 0); err == nil {
		return f
	}
	return nil
}

var errPickAborted = fmt.Errorf("cancelled")

// pickTUI: arrow keys + space checkbox list. ok=false: raw mode unavailable, use the number picker.
func pickTUI(in *os.File, cfg *Config, cands []*integration, chosen map[string]bool) (ok bool, err error) {
	if in == nil || !isTerminal(os.Stdout) || os.Getenv("TERM") == "dumb" {
		return false, nil
	}
	restoreOut := enableVT(os.Stdout)
	defer restoreOut()
	read, restore, err := rawKeys(in)
	if err != nil {
		return false, nil
	}
	defer restore()

	installed := map[string]bool{}
	width := 0
	for _, it := range cands {
		_, tracked := cfg.Integrations[it.id]
		installed[it.id] = tracked || it.installed()
		if n := len([]rune(it.label)); n > width {
			width = n
		}
	}
	view := len(cands)
	if _, h, e := term.GetSize(int(os.Stdout.Fd())); e == nil && h > 8 && view > h-5 {
		view = h - 5
	}
	cur, top, drawn := 0, 0, 0
	w := func(s string) { os.Stdout.WriteString(s) }
	w("\x1b[?25l") // hide cursor
	defer w("\x1b[?25h")
	draw := func() {
		if drawn > 0 {
			w(fmt.Sprintf("\r\x1b[%dA", drawn))
		}
		var b strings.Builder
		line := func(s string) { b.WriteString("\r\x1b[2K" + s + "\r\n") }
		n := countTrue(chosen)
		line("\x1b[1m" + tr(cfg, "Where should vibetime be installed?", "Куда ставить vibetime?") + "\x1b[0m \x1b[2m" +
			fmt.Sprintf(tr(cfg, "%d of %d selected", "выбрано %d из %d"), n, len(cands)) + "\x1b[0m")
		if cur < top {
			top = cur
		} else if cur >= top+view {
			top = cur - view + 1
		}
		for i := top; i < top+view && i < len(cands); i++ {
			it := cands[i]
			ptr, box := "  ", "\x1b[2m○\x1b[0m"
			if chosen[it.id] {
				box = "\x1b[32m●\x1b[0m"
			}
			label := it.label + strings.Repeat(" ", width-len([]rune(it.label)))
			if i == cur {
				ptr = "\x1b[36m›\x1b[0m "
				label = "\x1b[1m" + label + "\x1b[0m"
			}
			state := ""
			switch {
			case installed[it.id] && !chosen[it.id]:
				state = "\x1b[31m" + tr(cfg, "will be removed", "будет удалено") + "\x1b[0m"
			case installed[it.id]:
				state = "\x1b[2m" + tr(cfg, "installed", "стоит") + "\x1b[0m"
			case chosen[it.id]:
				state = "\x1b[32m" + tr(cfg, "new", "новое") + "\x1b[0m"
			}
			line(fmt.Sprintf(" %s%s %s  \x1b[2m%-6s\x1b[0m  %s", ptr, box, label, it.method, state))
		}
		more := ""
		if view < len(cands) {
			more = fmt.Sprintf("  [%d–%d / %d]", top+1, min(top+view, len(cands)), len(cands))
		}
		line("\x1b[2m" + tr(cfg, "↑↓ move · space toggle · a all · n none · Enter install · Esc cancel",
			"↑↓ выбор · пробел отметить · a все · n ничего · Enter поставить · Esc отмена") + more + "\x1b[0m")
		w(b.String())
		drawn = min(view, len(cands)) + 2
	}
	clear := func() {
		w(fmt.Sprintf("\r\x1b[%dA\x1b[J", drawn))
	}
	draw()
	for {
		k, e := read()
		if e != nil {
			clear()
			return true, errPickAborted
		}
		switch {
		case k == "\x1b[A" || k == "\x1bOA" || k == "k" || k == "\x1b[D":
			cur = (cur - 1 + len(cands)) % len(cands)
		case k == "\x1b[B" || k == "\x1bOB" || k == "j" || k == "\t" || k == "\x1b[C":
			cur = (cur + 1) % len(cands)
		case k == "\x1b[5~":
			cur = max(cur-view, 0)
		case k == "\x1b[6~":
			cur = min(cur+view, len(cands)-1)
		case k == "\x1b[H" || k == "\x1b[1~" || k == "g":
			cur = 0
		case k == "\x1b[F" || k == "\x1b[4~" || k == "G":
			cur = len(cands) - 1
		case k == " " || k == "x":
			chosen[cands[cur].id] = !chosen[cands[cur].id]
		case k == "a" || k == "A" || k == "ф":
			for _, it := range cands {
				chosen[it.id] = true
			}
		case k == "n" || k == "N" || k == "т":
			for _, it := range cands {
				chosen[it.id] = false
			}
		case k == "\r" || k == "\n" || k == "\r\n":
			clear()
			return true, nil
		case k == "\x1b" || k == "q" || k == "\x03" || k == "\x04":
			clear()
			return true, errPickAborted
		}
		draw()
	}
}
