// Package web serves the installer window. The window is an ordinary app-style browser window (Edge/Chrome --app)
// pointed at a tiny server on 127.0.0.1, so one UI works for installing, updating and uninstalling.
package web

import (
	"context"
	"crypto/rand"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"invoiceproc/installer/internal/core"
)

//go:embed ui/index.html
var indexHTML []byte

const idleGrace = 45 * time.Second // no browser polling for this long (and nothing running) => exit

type Server struct {
	Mode    string // "install" | "uninstall"
	P       core.Platform
	Payload fs.FS
	Man     core.Manifest
	Exe     string
	LogPath string
	// Uninstall mode: the folder being removed.
	UninstallDir string

	token    string
	addr     string
	mu       sync.Mutex
	prog     *core.Progress
	opts     core.Options
	lastSeen time.Time
	running  bool
	result   error
	quit     chan struct{}
	once     sync.Once
}

func NewToken() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func (s *Server) logSink() func(string) {
	var f *os.File
	if s.LogPath != "" {
		f, _ = os.OpenFile(s.LogPath, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	}
	return func(line string) {
		if f != nil {
			fmt.Fprintln(f, line)
		}
	}
}

func (s *Server) newProgress(rapid bool) *core.Progress {
	if s.Mode == "uninstall" {
		return core.NewProgress(core.UninstallSteps(), s.logSink())
	}
	return core.NewProgress(core.InstallSteps(rapid), s.logSink())
}

// Serve starts the UI and returns when the user is done (or has been gone for a while).
func (s *Server) Serve() (string, error) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return "", err
	}
	s.addr = ln.Addr().String()
	s.token = NewToken()
	s.quit = make(chan struct{})
	s.lastSeen = time.Now().Add(idleGrace) // first-load grace
	s.prog = s.newProgress(true)

	mux := http.NewServeMux()
	mux.HandleFunc("/", s.index)
	mux.HandleFunc("/api/state", s.guard(s.state))
	mux.HandleFunc("/api/start", s.guard(s.start))
	mux.HandleFunc("/api/launch", s.guard(s.launch))
	mux.HandleFunc("/api/browse", s.guard(s.browse))
	mux.HandleFunc("/api/quit", s.guard(func(w http.ResponseWriter, r *http.Request) { s.Quit(); writeJSON(w, map[string]bool{"ok": true}) }))
	srv := &http.Server{Handler: mux, ReadHeaderTimeout: 10 * time.Second}
	go srv.Serve(ln)

	url := fmt.Sprintf("http://%s/?t=%s", s.addr, s.token)
	if err := s.P.OpenAppWindow(url); err != nil {
		s.P.ShowMessage("Invoice Processor Setup", "Could not open the setup window: "+err.Error())
		return url, err
	}
	go s.watchdog()
	<-s.quit
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	_ = srv.Shutdown(ctx)
	s.mu.Lock()
	defer s.mu.Unlock()
	return url, s.result
}

func (s *Server) URL() string { return fmt.Sprintf("http://%s/?t=%s", s.addr, s.token) }

func (s *Server) Quit() { s.once.Do(func() { close(s.quit) }) }

func (s *Server) watchdog() {
	for {
		select {
		case <-s.quit:
			return
		case <-time.After(2 * time.Second):
		}
		s.mu.Lock()
		idle := !s.running && time.Since(s.lastSeen) > idleGrace
		s.mu.Unlock()
		if idle {
			s.Quit()
			return
		}
	}
}

// guard rejects requests that do not carry the session token or come from another Host (DNS rebinding).
func (s *Server) guard(h http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if r.Host != s.addr || r.Header.Get("X-Token") != s.token {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		s.mu.Lock()
		s.lastSeen = time.Now()
		s.mu.Unlock()
		h(w, r)
	}
}

func (s *Server) index(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path != "/" || r.Host != s.addr || r.URL.Query().Get("t") != s.token {
		http.NotFound(w, r)
		return
	}
	s.mu.Lock()
	s.lastSeen = time.Now()
	s.mu.Unlock()
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Write(indexHTML)
}

func writeJSON(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

func (s *Server) defaults() core.Options {
	d := core.Options{InstallDir: s.P.DefaultInstallDir(), Port: 8000, DesktopShortcut: true, KeepData: true}
	if dir, _ := s.P.ExistingInstall(); dir != "" {
		d.InstallDir = dir
		var cfg core.Config
		if core.ReadJSON(filepath.Join(dir, core.ConfigFile), &cfg) == nil && cfg.Port > 0 {
			d.Port = cfg.Port
			d.DesktopShortcut = cfg.DesktopLink != ""
		}
	}
	if s.Mode == "uninstall" && s.UninstallDir != "" {
		d.InstallDir = s.UninstallDir
	}
	return d
}

func (s *Server) state(w http.ResponseWriter, r *http.Request) {
	since, _ := strconv.Atoi(r.URL.Query().Get("since"))
	s.mu.Lock()
	prog, opts := s.prog, s.opts
	s.mu.Unlock()
	dir, ver := s.P.ExistingInstall()
	out := map[string]any{
		"mode": s.Mode, "version": core.Version, "defaults": s.defaults(), "opts": opts,
		"existing":       map[string]string{"dir": dir, "version": ver},
		"offline":        s.Man.HasWheels,
		"trialPageLimit": s.Man.TrialPageLimit,
		"progress":       prog.Snapshot(since),
		"logPath":        s.LogPath,
		"platform":       s.P.Name(),
		"hasBrowse":      true,
		"installDirs":    nil,
	}
	writeJSON(w, out)
}

func (s *Server) start(w http.ResponseWriter, r *http.Request) {
	var o core.Options
	if err := json.NewDecoder(io.LimitReader(r.Body, 1<<16)).Decode(&o); err != nil {
		http.Error(w, "bad request", http.StatusBadRequest)
		return
	}
	s.mu.Lock()
	if s.running {
		s.mu.Unlock()
		http.Error(w, "already running", http.StatusConflict)
		return
	}
	d := s.defaults()
	if strings.TrimSpace(o.InstallDir) == "" {
		o.InstallDir = d.InstallDir
	}
	if o.Port == 0 {
		o.Port = d.Port
	}
	o.InstallDir = filepath.Clean(strings.TrimSpace(o.InstallDir))
	if s.Mode == "uninstall" {
		o.InstallDir = s.UninstallDir
	} else if err := firstErr(core.ValidateDir(o.InstallDir), core.ValidatePort(o.Port)); err != nil {
		s.mu.Unlock()
		http.Error(w, err.Error(), http.StatusBadRequest) // shown next to the field; the run is not started
		return
	}
	s.opts, s.running, s.result = o, true, nil
	s.prog = s.newProgress(o.RapidOCR)
	prog := s.prog
	s.mu.Unlock()
	go s.run(o, prog)
	writeJSON(w, map[string]bool{"ok": true})
}

func firstErr(errs ...error) error {
	for _, e := range errs {
		if e != nil {
			return e
		}
	}
	return nil
}

func (s *Server) run(o core.Options, prog *core.Progress) {
	tmp, _ := os.MkdirTemp("", "invoice-processor-setup-")
	defer os.RemoveAll(tmp)
	in := &core.Installer{P: s.P, Payload: s.Payload, Opts: o, Prog: prog, Man: s.Man, TempDir: tmp, Exe: s.Exe}
	var err error
	if s.Mode == "uninstall" {
		err = in.Uninstall(context.Background())
	} else {
		err = in.Install(context.Background())
	}
	s.mu.Lock()
	s.running = false
	s.result = err
	s.lastSeen = time.Now()
	s.mu.Unlock()
}

func (s *Server) launch(w http.ResponseWriter, r *http.Request) {
	s.mu.Lock()
	dir := s.opts.InstallDir
	s.mu.Unlock()
	if err := s.P.LaunchUnelevated(filepath.Join(dir, core.LauncherName)); err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	writeJSON(w, map[string]bool{"ok": true})
}

func (s *Server) browse(w http.ResponseWriter, r *http.Request) {
	p, err := s.P.PickFolder(r.URL.Query().Get("start"))
	if err != nil {
		writeJSON(w, map[string]string{"error": err.Error()})
		return
	}
	writeJSON(w, map[string]string{"path": p})
}
