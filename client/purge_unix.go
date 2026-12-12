//go:build !windows

package main

import "os"

func purgeDir(dir string) error { return os.RemoveAll(dir) }
