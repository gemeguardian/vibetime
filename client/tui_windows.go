//go:build windows

package main

import (
	"os"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

// enableVT turns on ANSI escape processing for the console (Windows 10+).
func enableVT(f *os.File) func() {
	h := windows.Handle(f.Fd())
	var mode uint32
	if windows.GetConsoleMode(h, &mode) != nil {
		return func() {}
	}
	_ = windows.SetConsoleMode(h, mode|windows.ENABLE_VIRTUAL_TERMINAL_PROCESSING|windows.ENABLE_PROCESSED_OUTPUT)
	return func() { _ = windows.SetConsoleMode(h, mode) }
}

var procReadConsoleInputW = syscall.NewLazyDLL("kernel32.dll").NewProc("ReadConsoleInputW")

// INPUT_RECORD with the KEY_EVENT_RECORD member of the union.
type inputRecord struct {
	eventType uint16
	_         uint16
	keyDown   int32
	repeat    uint16
	vk        uint16
	scan      uint16
	char      uint16
	ctrlState uint32
}

// rawKeys reads key events straight from the console (virtual-key codes): works the same in
// conhost, Windows Terminal and ConPTY (ssh) regardless of VT input support.
func rawKeys(in *os.File) (func() (string, error), func(), error) {
	h := windows.Handle(in.Fd())
	var mode uint32
	if err := windows.GetConsoleMode(h, &mode); err != nil {
		return nil, nil, err
	}
	raw := mode &^ (windows.ENABLE_ECHO_INPUT | windows.ENABLE_LINE_INPUT | windows.ENABLE_PROCESSED_INPUT |
		windows.ENABLE_VIRTUAL_TERMINAL_INPUT | windows.ENABLE_MOUSE_INPUT | windows.ENABLE_WINDOW_INPUT)
	if err := windows.SetConsoleMode(h, raw); err != nil {
		return nil, nil, err
	}
	vks := map[uint16]string{0x26: "\x1b[A", 0x28: "\x1b[B", 0x25: "\x1b[D", 0x27: "\x1b[C", 0x21: "\x1b[5~",
		0x22: "\x1b[6~", 0x24: "\x1b[H", 0x23: "\x1b[F", 0x0D: "\r", 0x1B: "\x1b", 0x20: " ", 0x09: "\t"}
	read := func() (string, error) {
		for {
			var rec inputRecord
			var n uint32
			r, _, err := procReadConsoleInputW.Call(uintptr(h), uintptr(unsafe.Pointer(&rec)), 1, uintptr(unsafe.Pointer(&n)))
			if r == 0 {
				return "", err
			}
			if n == 0 || rec.eventType != 1 || rec.keyDown == 0 { // KEY_EVENT, key press only
				continue
			}
			if rec.char == 3 || rec.char == 4 { // Ctrl+C / Ctrl+D
				return "\x03", nil
			}
			if k, ok := vks[rec.vk]; ok {
				return k, nil
			}
			if rec.char != 0 {
				return string(rune(rec.char)), nil
			}
		}
	}
	return read, func() { _ = windows.SetConsoleMode(h, mode) }, nil
}
