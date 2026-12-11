// InvoiceProcessor.exe is what the shortcuts run. It starts the local server if needed and opens the app in the
// browser. Other modes: --stop, --uninstall, --no-browser.
package main

import (
	"context"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"invoiceproc/installer/internal/core"
	"invoiceproc/installer/internal/web"
)

type serverInfo struct {
	PID  int `json:"pid"`
	Port int `json:"port"`
}

func main() {
	fl := flag.NewFlagSet("launcher", flag.ContinueOnError)
	stop := fl.Bool("stop", false, "stop the background server")
	uninstall := fl.Bool("uninstall", false, "remove Invoice Processor")
	noBrowser := fl.Bool("no-browser", false, "start the server but do not open the browser")
	elevated := fl.Bool("elevated", false, "internal: started with administrator permission")
	if err := fl.Parse(os.Args[1:]); err != nil {
		os.Exit(2)
	}
	p := core.NewPlatform()
	exe, _ := os.Executable()
	dir := filepath.Dir(exe)
	var cfg core.Config
	if err := core.ReadJSON(filepath.Join(dir, core.ConfigFile), &cfg); err != nil {
		p.ShowMessage(core.AppName, "The installation is incomplete (config.json is missing). Please run Setup again.")
		os.Exit(1)
	}

	switch {
	case *uninstall:
		if !*elevated && !p.IsAdmin() {
			if err := p.Relaunch([]string{"--uninstall"}); err != nil {
				p.ShowMessage(core.AppName, err.Error())
			}
			return
		}
		srv := &web.Server{Mode: "uninstall", P: p, Exe: exe, UninstallDir: dir, LogPath: filepath.Join(os.TempDir(), "InvoiceProcessor-Uninstall.log")}
		_, _ = srv.Serve()
	case *stop:
		if stopServer(cfg) {
			p.ShowMessage(core.AppName, "Invoice Processor was stopped.")
		} else {
			p.ShowMessage(core.AppName, "Invoice Processor was not running.")
		}
	default:
		if err := startAndOpen(p, cfg, !*noBrowser); err != nil {
			p.ShowMessage(core.AppName, err.Error())
			os.Exit(1)
		}
	}
}

func infoPath(cfg core.Config) string { return filepath.Join(cfg.DataRoot, "server.json") }

func healthy(port int) bool {
	c := &http.Client{Timeout: 1500 * time.Millisecond}
	resp, err := c.Get(fmt.Sprintf("http://127.0.0.1:%d/api/health", port))
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode < 600
}

func portFree(port int) bool {
	ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil {
		return false
	}
	ln.Close()
	return true
}

func startAndOpen(p core.Platform, cfg core.Config, open bool) error {
	var cur serverInfo
	if core.ReadJSON(infoPath(cfg), &cur) == nil && cur.Port > 0 && healthy(cur.Port) {
		if open {
			openURL(cur.Port)
		}
		return nil
	}
	port := cfg.Port
	for tries := 0; !portFree(port); tries++ {
		if tries > 30 {
			return fmt.Errorf("No free port was found near %d. Close the program that is using it, or run Setup again and pick another port.", cfg.Port)
		}
		port++
	}
	_ = os.MkdirAll(cfg.LogDir, 0o755)
	logf, err := os.OpenFile(filepath.Join(cfg.LogDir, "server.log"), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return err
	}
	defer logf.Close()
	fmt.Fprintf(logf, "\n==== %s starting on port %d ====\n", time.Now().Format(time.RFC3339), port)
	cmd := exec.Command(cfg.Python, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", fmt.Sprint(port))
	cmd.Dir = cfg.BackendDir
	cmd.Env = append(os.Environ(), cfg.Env()...)
	cmd.Stdout, cmd.Stderr = logf, logf
	detach(cmd)
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("Could not start the Invoice Processor service: %v", err)
	}
	exited := make(chan error, 1)
	go func() { exited <- cmd.Wait() }()
	_ = core.WriteJSON(infoPath(cfg), serverInfo{PID: cmd.Process.Pid, Port: port})

	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	for {
		select {
		case <-exited:
			return fmt.Errorf("The Invoice Processor service stopped right after starting.\n\n%s\n\nFull log: %s", tail(filepath.Join(cfg.LogDir, "server.log"), 6), filepath.Join(cfg.LogDir, "server.log"))
		case <-ctx.Done():
			return fmt.Errorf("The Invoice Processor service did not respond within 90 seconds. See %s", filepath.Join(cfg.LogDir, "server.log"))
		case <-time.After(400 * time.Millisecond):
			if healthy(port) {
				if open {
					openURL(port)
				}
				return nil
			}
		}
	}
}

func stopServer(cfg core.Config) bool {
	var cur serverInfo
	if core.ReadJSON(infoPath(cfg), &cur) != nil || cur.PID == 0 {
		return false
	}
	killTree(cur.PID)
	_ = os.Remove(infoPath(cfg))
	return true
}

func tail(path string, n int) string {
	b, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	lines := strings.Split(strings.TrimSpace(string(b)), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return strings.Join(lines, "\n")
}
