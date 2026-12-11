package core

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// Version is overridden at build time (-ldflags "-X invoiceproc/installer/internal/core.Version=1.2.3").
var Version = "1.0.0"

// RetryDelay is the pause between pip attempts (tests set it to zero).
var RetryDelay = 3 * time.Second

var errSkip = errors.New("skip")

func skip(reason string) error { return fmt.Errorf("%w:%s", errSkip, reason) }

func skipReason(err error) (string, bool) {
	if err != nil && errors.Is(err, errSkip) {
		return strings.TrimPrefix(err.Error(), errSkip.Error()+":"), true
	}
	return "", false
}

// Installer runs the install / uninstall sequence.
type Installer struct {
	P       Platform
	Payload fs.FS
	Opts    Options
	Prog    *Progress
	Man     Manifest
	TempDir string
	// Exe is the program that is running (needed so uninstall does not delete itself while running).
	Exe string
}

func InstallSteps(rapid bool) []StepInfo {
	all := []StepInfo{
		{ID: "check", Title: "Checking your computer", Weight: 2},
		{ID: "stop", Title: "Closing any running copy", Weight: 1},
		{ID: "app", Title: "Copying Invoice Processor", Weight: 4},
		{ID: "python", Title: "Installing the Python runtime", Weight: 10},
		{ID: "deps", Title: "Installing Python libraries (needs internet)", Weight: 35},
		{ID: "tesseract", Title: "Installing the Tesseract OCR engine", Weight: 22},
		{ID: "poppler", Title: "Installing PDF tools", Weight: 4},
		{ID: "rapid", Title: "Installing the optional RapidOCR engine", Weight: 8},
		{ID: "config", Title: "Configuring", Weight: 2},
		{ID: "shortcuts", Title: "Creating shortcuts", Weight: 2},
		{ID: "verify", Title: "Testing the installation", Weight: 8},
	}
	if rapid {
		return all
	}
	out := all[:0:0]
	for _, st := range all {
		if st.ID != "rapid" { // not selected: do not even list it
			out = append(out, st)
		}
	}
	return out
}

func UninstallSteps() []StepInfo {
	return []StepInfo{
		{ID: "stop", Title: "Closing the running program", Weight: 2},
		{ID: "tesseract", Title: "Removing Tesseract", Weight: 4},
		{ID: "shortcuts", Title: "Removing shortcuts", Weight: 1},
		{ID: "registry", Title: "Removing the Apps & features entry", Weight: 1},
		{ID: "data", Title: "Your documents and learned layouts", Weight: 1},
		{ID: "files", Title: "Deleting program files", Weight: 6},
	}
}

func (in *Installer) paths() (c Config) {
	d := in.Opts.InstallDir
	root := in.P.DataRoot()
	c = Config{
		Version: Version, InstallDir: d, Port: in.Opts.Port, TrialPageLimit: in.Man.TrialPageLimit,
		DataRoot: root, DataDir: filepath.Join(root, "data"), LogDir: filepath.Join(root, "logs"),
		Python:       filepath.Join(d, "python", "python.exe"),
		BackendDir:   filepath.Join(d, "app", "backend"),
		FrontendDist: filepath.Join(d, "app", "frontend", "dist"),
		TesseractCmd: filepath.Join(d, "tesseract", "tesseract.exe"),
		TessdataDir:  filepath.Join(d, "tesseract", "tessdata"),
		StartMenuDir: filepath.Join(in.P.StartMenuDir()),
	}
	if in.Opts.DesktopShortcut {
		c.DesktopLink = filepath.Join(in.P.DesktopDir(), AppName+".lnk")
	}
	return c
}

func (in *Installer) step(id string, fn func() error) error {
	in.Prog.Begin(id)
	err := fn()
	if reason, ok := skipReason(err); ok {
		in.Prog.Skip(reason)
		return nil
	}
	if err != nil {
		in.Prog.Fail(err)
		return err
	}
	in.Prog.Complete("")
	return nil
}

// Install runs every step. It is safe to run again after a failure or over an existing install (data is kept).
func (in *Installer) Install(ctx context.Context) error {
	in.Prog.Start()
	if err := ValidateDir(in.Opts.InstallDir); err != nil {
		in.Prog.Begin("check")
		in.Prog.Fail(err)
		return err
	}
	if err := ValidatePort(in.Opts.Port); err != nil {
		in.Prog.Begin("check")
		in.Prog.Fail(err)
		return err
	}
	cfg := in.paths()
	var st State
	_ = ReadJSON(filepath.Join(cfg.InstallDir, StateFile), &st)
	pythonFresh := false

	steps := []struct {
		id string
		fn func() error
	}{
		{"check", func() error { return in.check(cfg) }},
		{"stop", func() error { return in.stop(cfg) }},
		{"app", func() error { return in.copyApp(cfg) }},
		{"python", func() error {
			if st.PythonSig == in.Man.PythonSig && fileExists(cfg.Python) {
				return skip("already installed")
			}
			pythonFresh = true
			return in.extract("python.tar.gz", cfg.InstallDir, filepath.Join(cfg.InstallDir, "python"))
		}},
		{"deps", func() error {
			if !pythonFresh && st.RequirementH == in.Man.RequirementsH && st.RequirementH != "" {
				return skip("already installed")
			}
			return in.pipInstall(ctx, cfg)
		}},
		{"tesseract", func() error {
			if st.TesseractSig == in.Man.TesseractSig && fileExists(cfg.TesseractCmd) {
				return skip("already installed")
			}
			return in.installTesseract(ctx, cfg)
		}},
		{"poppler", func() error { return in.installPoppler(&cfg) }},
		{"rapid", func() error { return in.installRapid(ctx, cfg, st) }},
		{"config", func() error { return in.configure(cfg) }},
		{"shortcuts", func() error { return in.shortcuts(cfg) }},
		{"verify", func() error { return in.verify(ctx, cfg) }},
	}
	for _, s := range steps {
		if ctx.Err() != nil {
			err := fmt.Errorf("Setup was cancelled")
			in.Prog.Fail(err)
			return err
		}
		if err := in.step(s.id, s.fn); err != nil {
			return err
		}
	}
	_ = WriteJSON(filepath.Join(cfg.InstallDir, StateFile), State{
		Version: Version, PythonSig: in.Man.PythonSig, RequirementH: in.Man.RequirementsH,
		TesseractSig: in.Man.TesseractSig, Rapid: in.Opts.RapidOCR || st.Rapid,
	})
	in.Prog.Finish()
	return nil
}

// ---------------------------------------------------------------- steps

func (in *Installer) check(cfg Config) error {
	in.Prog.Logf("Install folder: %s", cfg.InstallDir)
	in.Prog.Logf("Platform: %s", in.P.Name())
	// A folder that already holds something that is not ours is never overwritten.
	if entries, err := os.ReadDir(cfg.InstallDir); err == nil && len(entries) > 0 && !fileExists(filepath.Join(cfg.InstallDir, Marker)) {
		return fmt.Errorf("The folder %s already contains other files. Choose an empty folder or a new one.", cfg.InstallDir)
	}
	free, err := in.P.FreeSpace(cfg.InstallDir)
	if err == nil {
		in.Prog.Logf("Free space: %d MB", free/1_000_000)
		if free < MinFreeBytes {
			return fmt.Errorf("Not enough free disk space: %d MB available, about %d MB needed.", free/1_000_000, MinFreeBytes/1_000_000)
		}
	}
	in.Prog.Frac(0.5)
	if !in.P.HasVCRuntime() {
		in.Prog.Detail("Installing Microsoft Visual C++ runtime")
		in.Prog.Logf("The Microsoft Visual C++ runtime is missing; installing it (needs internet).")
		if err := in.P.InstallVCRuntime(context.Background(), in.Prog.lineLogger()); err != nil {
			return fmt.Errorf("The Microsoft Visual C++ runtime is required but could not be installed: %v. Install it from https://aka.ms/vs/17/release/vc_redist.x64.exe and run Setup again.", err)
		}
	}
	return os.MkdirAll(cfg.InstallDir, 0o755)
}

func (p *Progress) lineLogger() func(string) {
	return func(s string) {
		if strings.TrimSpace(s) != "" {
			p.Logf("   %s", s)
		}
	}
}

func (in *Installer) stop(cfg Config) error {
	if !fileExists(filepath.Join(cfg.InstallDir, Marker)) {
		return skip("not installed yet")
	}
	return in.P.StopApp(cfg.InstallDir)
}

func (in *Installer) extract(archive, dest, label string) error {
	if label != "" {
		if err := os.RemoveAll(label); err != nil {
			return fmt.Errorf("Could not replace %s: %v. Is Invoice Processor still running?", label, err)
		}
	}
	n, err := ExtractTarGz(in.Payload, archive, dest, func(f float64, file string) {
		in.Prog.Frac(f)
		if file != "" {
			in.Prog.Detail(filepath.Base(file))
		}
	})
	if err != nil {
		return err
	}
	in.Prog.Logf("   %d files", n)
	return nil
}

func (in *Installer) copyApp(cfg Config) error {
	if err := in.extract("app.tar.gz", filepath.Join(cfg.InstallDir, "app"), filepath.Join(cfg.InstallDir, "app")); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(cfg.InstallDir, Marker), []byte("Invoice Processor "+Version+"\n"), 0o644)
}

var pipLine = regexp.MustCompile(`^(Collecting|Downloading|Using cached|Installing collected|Successfully installed)`)

// pipBase returns pip's arguments. If the installer was built with an offline package cache (wheels.tar.gz) pip is
// pointed at it and never touches the network.
func (in *Installer) pipBase() []string {
	args := []string{"-m", "pip", "install", "--no-warn-script-location", "--disable-pip-version-check", "--progress-bar", "off"}
	wheels := filepath.Join(in.TempDir, "wheels")
	if in.Man.HasWheels && !fileExists(wheels) {
		if _, err := ExtractTarGz(in.Payload, "wheels.tar.gz", in.TempDir, nil); err == nil {
			in.Prog.Logf("   using the offline package cache bundled with this installer")
		}
	}
	if fileExists(wheels) {
		args = append(args, "--no-index", "--find-links", wheels)
	}
	return args
}

func (in *Installer) pipInstall(ctx context.Context, cfg Config) error {
	args := append(in.pipBase(), "-r", filepath.Join(cfg.BackendDir, "requirements.txt"))
	return in.runPip(ctx, cfg, args, 3)
}

// runPip runs pip with retries, turning its output into progress. pip does not know the total number of packages,
// so progress is the number collected so far against a generous estimate, capped below 100% until pip says it is done.
func (in *Installer) runPip(ctx context.Context, cfg Config, args []string, attempts int) error {
	const expected = 22.0
	var last error
	for try := 1; try <= attempts; try++ {
		collected := 0.0
		err := in.P.Run(ctx, Cmd{Dir: cfg.BackendDir, Env: cfg.Env(), Name: cfg.Python, Args: args}, func(line string) {
			line = strings.TrimSpace(line)
			if line == "" {
				return
			}
			in.Prog.Logf("   %s", line)
			if strings.HasPrefix(line, "Collecting") {
				collected++
				in.Prog.Detail(strings.TrimPrefix(line, "Collecting "))
				in.Prog.Frac(math.Min(0.85, collected/expected))
			} else if strings.HasPrefix(line, "Installing collected") {
				in.Prog.Detail("Installing packages")
				in.Prog.Frac(0.9)
			}
		})
		if err == nil {
			return nil
		}
		last = err
		in.Prog.Logf("   attempt %d of %d failed: %v", try, attempts, err)
		if try < attempts {
			in.Prog.Detail(fmt.Sprintf("Retrying (%d of %d)", try+1, attempts))
			select {
			case <-time.After(RetryDelay):
			case <-ctx.Done():
				return ctx.Err()
			}
		}
	}
	return fmt.Errorf("Could not install the Python libraries (%v). This step needs internet access. Check the connection or proxy settings, then press Retry.", last)
}

func (in *Installer) installTesseract(ctx context.Context, cfg Config) error {
	tmp := filepath.Join(in.TempDir, "tesseract-setup.exe")
	if err := CopyOut(in.Payload, "tesseract-setup.exe", tmp, 0o755); err != nil {
		return err
	}
	defer os.Remove(tmp)
	dir := filepath.Join(cfg.InstallDir, "tesseract")
	in.Prog.Detail("Running the Tesseract setup quietly")
	err := in.P.RunTesseractSetup(ctx, tmp, dir, func(el time.Duration) {
		// the Tesseract installer reports nothing: creep towards 95% over about a minute
		in.Prog.Frac(0.95 * (1 - math.Exp(-el.Seconds()/25)))
	})
	if err != nil {
		return fmt.Errorf("The Tesseract installer failed: %v", err)
	}
	if !fileExists(cfg.TesseractCmd) {
		return fmt.Errorf("Tesseract finished but %s was not created.", cfg.TesseractCmd)
	}
	if !fileExists(filepath.Join(cfg.TessdataDir, "eng.traineddata")) {
		return fmt.Errorf("Tesseract was installed without its English language data (%s).", filepath.Join(cfg.TessdataDir, "eng.traineddata"))
	}
	return nil
}

func (in *Installer) installPoppler(cfg *Config) error {
	dir := filepath.Join(cfg.InstallDir, "poppler")
	if err := in.extract("poppler.tar.gz", cfg.InstallDir, dir); err != nil {
		return err
	}
	var found string
	_ = filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() && strings.EqualFold(d.Name(), "pdftoppm.exe") && found == "" {
			found = filepath.Dir(p)
		}
		return nil
	})
	if found == "" {
		return fmt.Errorf("The PDF tools were unpacked but pdftoppm.exe was not found in %s.", dir)
	}
	cfg.PopplerPath = found
	return nil
}

func (in *Installer) installRapid(ctx context.Context, cfg Config, _ State) error {
	if !in.Opts.RapidOCR {
		return skip("not selected")
	}
	args := append(in.pipBase(), "rapidocr-onnxruntime")
	if err := in.runPip(ctx, cfg, args, 2); err != nil {
		// optional: never fail the whole installation because of it
		in.Prog.Logf("   RapidOCR could not be installed (%v). The app works without it; you can install it later.", err)
		return skip("could not be installed (optional)")
	}
	return nil
}

func (in *Installer) configure(cfg Config) error {
	for _, d := range []string{cfg.DataDir, cfg.LogDir} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			return fmt.Errorf("Could not create %s: %v", d, err)
		}
	}
	if err := in.P.GrantUsersModify(cfg.DataRoot); err != nil {
		in.Prog.Logf("   could not set folder permissions: %v", err)
	}
	if err := CopyOut(in.Payload, LauncherName, filepath.Join(cfg.InstallDir, LauncherName), 0o755); err != nil {
		return err
	}
	if err := WriteJSON(filepath.Join(cfg.InstallDir, ConfigFile), cfg); err != nil {
		return err
	}
	// byte-compile so the first start is fast and works from a read-only folder
	_ = in.P.Run(context.Background(), Cmd{Dir: cfg.BackendDir, Env: cfg.Env(), Name: cfg.Python, Args: []string{"-m", "compileall", "-q", "app"}}, func(string) {})
	return nil
}

func (in *Installer) shortcuts(cfg Config) error {
	exe := filepath.Join(cfg.InstallDir, LauncherName)
	links := []Shortcut{
		{Path: filepath.Join(cfg.StartMenuDir, AppName+".lnk"), Target: exe, WorkDir: cfg.InstallDir, Description: "Read invoices and review the extracted fields", Icon: exe},
		{Path: filepath.Join(cfg.StartMenuDir, "Stop "+AppName+".lnk"), Target: exe, Args: "--stop", WorkDir: cfg.InstallDir, Description: "Stop the Invoice Processor background service", Icon: exe},
		{Path: filepath.Join(cfg.StartMenuDir, "Uninstall "+AppName+".lnk"), Target: exe, Args: "--uninstall", WorkDir: cfg.InstallDir, Description: "Remove Invoice Processor", Icon: exe},
	}
	if cfg.DesktopLink != "" {
		links = append(links, Shortcut{Path: cfg.DesktopLink, Target: exe, WorkDir: cfg.InstallDir, Description: AppName, Icon: exe})
	}
	for _, l := range links {
		if err := os.MkdirAll(filepath.Dir(l.Path), 0o755); err != nil {
			return err
		}
		if err := in.P.CreateShortcut(l); err != nil {
			return fmt.Errorf("Could not create the shortcut %s: %v", filepath.Base(l.Path), err)
		}
	}
	return in.P.RegisterUninstall(UninstallEntry{Dir: cfg.InstallDir, Version: Version, Exe: exe, SizeKB: dirSizeKB(cfg.InstallDir)})
}

// verify proves the whole chain works: imports, Tesseract, the language data, and a real OCR read of a generated image.
const verifyPy = `
import os, sys
from PIL import Image, ImageDraw, ImageFont
import cv2, numpy, starlette, uvicorn, pytesseract, pdf2image
from app import ocr
v = pytesseract.get_tesseract_version()
img = Image.new("RGB", (460, 100), "white")
font = None
for f in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf"):
    try:
        font = ImageFont.truetype(f, 44); break
    except Exception:
        pass
if font is None:
    try:
        font = ImageFont.load_default(size=44)
    except Exception:
        font = ImageFont.load_default()
ImageDraw.Draw(img).text((14, 20), "Invoice 12345", fill="black", font=font)
txt = pytesseract.image_to_string(img, lang="eng").strip()
assert "12345" in txt.replace(" ", ""), "OCR self-test read %r instead of 'Invoice 12345'" % txt
assert os.path.exists(os.path.join(os.environ["POPPLER_PATH"], "pdftoppm.exe")), "pdftoppm.exe not found"
print("OK tesseract", v, "| read:", txt)
`

func (in *Installer) verify(ctx context.Context, cfg Config) error {
	var out []string
	err := in.P.Run(ctx, Cmd{Dir: cfg.BackendDir, Env: cfg.Env(), Name: cfg.Python, Args: []string{"-c", verifyPy}}, func(l string) {
		in.Prog.Logf("   %s", strings.TrimSpace(l))
		out = append(out, l)
	})
	if err != nil {
		hint := ""
		if joined := strings.Join(out, " "); strings.Contains(joined, "DLL load failed") {
			hint = " A required Windows component is missing; installing the Microsoft Visual C++ runtime (https://aka.ms/vs/17/release/vc_redist.x64.exe) usually fixes this."
		}
		return fmt.Errorf("The self-test failed: %s.%s See the log for details.", lastLine(out, err), hint)
	}
	return nil
}

// ---------------------------------------------------------------- uninstall

func (in *Installer) Uninstall(ctx context.Context) error {
	in.Prog.Start()
	dir := in.Opts.InstallDir
	if !fileExists(filepath.Join(dir, Marker)) {
		in.Prog.Begin("stop")
		err := fmt.Errorf("%s does not look like an Invoice Processor folder, so nothing was deleted.", dir)
		in.Prog.Fail(err)
		return err
	}
	var cfg Config
	_ = ReadJSON(filepath.Join(dir, ConfigFile), &cfg)
	steps := []struct {
		id string
		fn func() error
	}{
		{"stop", func() error { return in.P.StopApp(dir) }},
		{"tesseract", func() error {
			un := filepath.Join(dir, "tesseract", "uninstall.exe")
			if !fileExists(un) {
				return skip("not present")
			}
			return in.P.Run(ctx, Cmd{Name: un, Args: []string{"/S", "_?=" + filepath.Join(dir, "tesseract")}}, in.Prog.lineLogger())
		}},
		{"shortcuts", func() error {
			sm := cfg.StartMenuDir
			if sm == "" {
				sm = in.P.StartMenuDir()
			}
			_ = in.P.RemoveShortcutDir(sm)
			if cfg.DesktopLink != "" {
				_ = os.Remove(cfg.DesktopLink)
			}
			return nil
		}},
		{"registry", func() error { return in.P.UnregisterUninstall() }},
		{"data", func() error {
			root := cfg.DataRoot
			if root == "" {
				root = in.P.DataRoot()
			}
			if in.Opts.KeepData {
				return skip("kept in " + root)
			}
			return os.RemoveAll(root)
		}},
		{"files", func() error { return in.removeFiles(dir) }},
	}
	for _, s := range steps {
		if err := in.step(s.id, s.fn); err != nil {
			// removing things is best-effort: report but keep going where possible
			in.Prog.Logf("   continuing after: %v", err)
			if s.id == "files" {
				return err
			}
			in.Prog.Resume() // Fail() marked the whole run failed; removal carries on regardless
		}
	}
	in.Prog.Finish()
	return nil
}

// removeFiles deletes everything except the running program, which is removed after exit.
func (in *Installer) removeFiles(dir string) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	self, _ := filepath.Abs(in.Exe)
	for i, e := range entries {
		p := filepath.Join(dir, e.Name())
		if strings.EqualFold(p, self) {
			continue
		}
		in.Prog.Detail(e.Name())
		if err := os.RemoveAll(p); err != nil {
			return fmt.Errorf("Could not delete %s: %v. Close any program using it and try again.", p, err)
		}
		in.Prog.Frac(float64(i+1) / float64(len(entries)))
	}
	if self != "" && strings.EqualFold(filepath.Dir(self), filepath.Clean(dir)) {
		return in.P.RemoveLater(dir, self)
	}
	return os.Remove(dir)
}

// ---------------------------------------------------------------- helpers

func fileExists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

func dirSizeKB(dir string) int {
	var n int64
	_ = filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			if info, e := d.Info(); e == nil {
				n += info.Size()
			}
		}
		return nil
	})
	return int(n / 1024)
}

func lastLine(lines []string, err error) string {
	for i := len(lines) - 1; i >= 0; i-- {
		if s := strings.TrimSpace(lines[i]); s != "" {
			return s
		}
	}
	return err.Error()
}

func Sig(b []byte) string {
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:8])
}
