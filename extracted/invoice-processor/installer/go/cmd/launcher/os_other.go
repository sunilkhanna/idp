//go:build !windows

package main

import (
	"fmt"
	"os"
	"os/exec"
	"syscall"
)

func detach(cmd *exec.Cmd) { cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true} }

func openURL(port int) { fmt.Printf("OPEN http://localhost:%d/\n", port) }

func killTree(pid int) {
	if p, err := os.FindProcess(pid); err == nil {
		_ = syscall.Kill(-pid, syscall.SIGTERM)
		_ = p.Kill()
	}
}
