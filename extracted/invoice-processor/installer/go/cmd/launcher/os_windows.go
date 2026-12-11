//go:build windows

package main

import (
	"fmt"
	"os/exec"
	"syscall"
)

func detach(cmd *exec.Cmd) {
	// no console window, and the server keeps running after the launcher exits
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000 | 0x00000008 | 0x00000200}
}

func openURL(port int) {
	_ = exec.Command("rundll32", "url.dll,FileProtocolHandler", fmt.Sprintf("http://localhost:%d/", port)).Start()
}

func killTree(pid int) {
	c := exec.Command("taskkill", "/PID", fmt.Sprint(pid), "/T", "/F")
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	_ = c.Run()
}
