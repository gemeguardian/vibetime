//go:build !windows

package main

import (
	"os"

	"golang.org/x/term"
)

func enableVT(*os.File) func() { return func() {} }

// rawKeys: raw mode on the tty; each read returns one key as its byte sequence ("\x1b[A", " ").
func rawKeys(in *os.File) (func() (string, error), func(), error) {
	old, err := term.MakeRaw(int(in.Fd()))
	if err != nil {
		return nil, nil, err
	}
	buf := make([]byte, 16)
	read := func() (string, error) {
		n, err := in.Read(buf)
		return string(buf[:n]), err
	}
	return read, func() { _ = term.Restore(int(in.Fd()), old) }, nil
}
