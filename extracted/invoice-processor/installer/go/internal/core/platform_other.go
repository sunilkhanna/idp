//go:build !windows

package core

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// simPlatform is used on non-Windows systems. It performs the file operations for real inside SIM_ROOT and only RECORDS
// the Windows-specific ones (shortcuts, registry, running the Tesseract setup), so the full installer flow, UI and
// error handling can be exercised on any machine. SIM_FAST=1 removes the artificial delays; SIM_FAIL=deps:N makes pip
// fail N times (to test the retry / failure screens).
type simPlatform struct {
	root string
	mu   sync.Mutex
	fail map[string]int
}

func NewPlatform() Platform {
	root := os.Getenv("SIM_ROOT")
	if root == "" {
		root = filepath.Join(os.TempDir(), "invoice-processor-sim")
	}
	_ = os.MkdirAll(root, 0o755)
	p := &simPlatform{root: root, fail: map[string]int{}}
	if f := os.Getenv("SIM_FAIL"); f != "" {
		name, n, _ := strings.Cut(f, ":")
		c := 1
		fmt.Sscanf(n, "%d", &c)
		p.fail[name] = c
	}
	return p
}

func (p *simPlatform) note(format string, a ...any) {
	p.mu.Lock()
	defer p.mu.Unlock()
	f, err := os.OpenFile(filepath.Join(p.root, "sim-actions.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err == nil {
		fmt.Fprintf(f, format+"\n", a...)
		f.Close()
	}
}

func (p *simPlatform) sleep(d time.Duration) {
	if os.Getenv("SIM_FAST") == "" {
		time.Sleep(d)
	}
}

func (p *simPlatform) Name() string                     { return "simulation (not Windows)" }
func (p *simPlatform) IsAdmin() bool                    { return true }
func (p *simPlatform) Relaunch(args []string) error     { p.note("relaunch elevated %v", args); return nil }
func (p *simPlatform) FreeSpace(string) (uint64, error) { return 50_000_000_000, nil }
func (p *simPlatform) HasVCRuntime() bool               { return os.Getenv("SIM_NO_VC") == "" }
func (p *simPlatform) StopApp(dir string) error         { p.note("stop app under %s", dir); return nil }
func (p *simPlatform) RemoveShortcutDir(dir string) error {
	p.note("remove shortcuts %s", dir)
	return os.RemoveAll(dir)
}
func (p *simPlatform) GrantUsersModify(dir string) error {
	p.note("grant Users modify on %s", dir)
	return nil
}
func (p *simPlatform) StartMenuDir() string { return filepath.Join(p.root, "StartMenu", AppName) }
func (p *simPlatform) DesktopDir() string   { return filepath.Join(p.root, "Desktop") }
func (p *simPlatform) DataRoot() string {
	return filepath.Join(p.root, "ProgramData", "InvoiceProcessor")
}
func (p *simPlatform) DefaultInstallDir() string {
	return filepath.Join(p.root, "Program Files", AppName)
}
func (p *simPlatform) OpenAppWindow(url string) error { fmt.Println("SETUP-URL", url); return nil }
func (p *simPlatform) LaunchUnelevated(path string, a ...string) error {
	p.note("launch %s %v", path, a)
	return nil
}
func (p *simPlatform) PickFolder(start string) (string, error) {
	return "", fmt.Errorf("folder chooser is not available in simulation")
}
func (p *simPlatform) ShowMessage(title, text string) { fmt.Println("MESSAGE", title, text) }
func (p *simPlatform) RemoveLater(dir, exe string) error {
	p.note("remove later %s (%s)", dir, exe)
	_ = os.Remove(exe)
	return os.Remove(dir)
}

func (p *simPlatform) InstallVCRuntime(_ context.Context, line func(string)) error {
	line("simulated VC++ runtime install")
	p.note("install vc runtime")
	return nil
}

func (p *simPlatform) CreateShortcut(s Shortcut) error {
	p.note("shortcut %s -> %s %s", s.Path, s.Target, s.Args)
	return os.WriteFile(s.Path, []byte(s.Target+" "+s.Args+"\n"), 0o644)
}

func (p *simPlatform) RegisterUninstall(u UninstallEntry) error {
	p.note("register uninstall %+v", u)
	return WriteJSON(filepath.Join(p.root, "registry.json"), u)
}

func (p *simPlatform) UnregisterUninstall() error {
	p.note("unregister uninstall")
	return os.Remove(filepath.Join(p.root, "registry.json"))
}

func (p *simPlatform) ExistingInstall() (string, string) {
	var u UninstallEntry
	if ReadJSON(filepath.Join(p.root, "registry.json"), &u) != nil {
		return "", ""
	}
	return u.Dir, u.Version
}

func (p *simPlatform) RunTesseractSetup(ctx context.Context, exe, dir string, tick func(time.Duration)) error {
	p.note("run tesseract setup %s /S /D=%s", exe, dir)
	start := time.Now()
	for i := 0; i < 8; i++ {
		p.sleep(250 * time.Millisecond)
		tick(time.Since(start) + time.Duration(i)*3*time.Second)
	}
	if p.shouldFail("tesseract") {
		return fmt.Errorf("simulated installer failure (exit code 2)")
	}
	_ = os.MkdirAll(filepath.Join(dir, "tessdata"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "tesseract.exe"), []byte("fake"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "uninstall.exe"), []byte("fake"), 0o755)
	return os.WriteFile(filepath.Join(dir, "tessdata", "eng.traineddata"), []byte("fake"), 0o644)
}

func (p *simPlatform) shouldFail(name string) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.fail[name] > 0 {
		p.fail[name]--
		return true
	}
	return false
}

// Run pretends to be python.exe: pip prints realistic lines, the self-test prints its success line.
func (p *simPlatform) Run(ctx context.Context, c Cmd, line func(string)) error {
	p.note("run %s %s", filepath.Base(c.Name), strings.Join(c.Args, " "))
	joined := strings.Join(c.Args, " ")
	switch {
	case strings.Contains(joined, "pip install"):
		if p.shouldFail("deps") {
			p.sleep(300 * time.Millisecond)
			line("ERROR: Could not find a version that satisfies the requirement starlette (simulated network failure)")
			return fmt.Errorf("python.exe exited with an error (exit status 1)")
		}
		for _, pkg := range []string{"starlette", "anyio", "idna", "sniffio", "uvicorn", "click", "h11", "python-multipart", "pytesseract", "packaging", "Pillow", "pdf2image", "opencv-python-headless", "numpy"} {
			line("Collecting " + pkg)
			p.sleep(120 * time.Millisecond)
			line("  Downloading " + pkg + "-1.0-py3-none-any.whl (1.2 MB)")
			p.sleep(120 * time.Millisecond)
		}
		line("Installing collected packages: numpy, Pillow, starlette")
		p.sleep(400 * time.Millisecond)
		line("Successfully installed numpy-2.0.0 Pillow-10.4.0 starlette-0.40.0")
	case strings.Contains(joined, "-c") && strings.Contains(joined, "get_tesseract_version"):
		p.sleep(500 * time.Millisecond)
		if p.shouldFail("verify") {
			line("ImportError: DLL load failed while importing cv2: The specified module could not be found.")
			return fmt.Errorf("python.exe exited with an error (exit status 1)")
		}
		line("OK tesseract 5.4.0.20240606 | read: Invoice 12345")
	default:
		p.sleep(100 * time.Millisecond)
	}
	return nil
}
