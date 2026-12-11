//go:build !windows

package core

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/fstest"
)

func fakePayload(t *testing.T) fstest.MapFS {
	t.Helper()
	return fstest.MapFS{
		"app.tar.gz":           {Data: targz(t, map[string]string{"backend/app/main.py": "print('hi')", "backend/requirements.txt": "starlette\n", "frontend/dist/index.html": "<html>"})},
		"python.tar.gz":        {Data: targz(t, map[string]string{"python/python.exe": "fake", "python/Lib/os.py": ""})},
		"poppler.tar.gz":       {Data: targz(t, map[string]string{"poppler/poppler-24/Library/bin/pdftoppm.exe": "fake"})},
		"tesseract-setup.exe":  {Data: []byte("MZ-fake")},
		"InvoiceProcessor.exe": {Data: []byte("MZ-launcher")},
	}
}

var testMan = Manifest{Version: "1.0.0", PythonSig: "py1", TesseractSig: "tess1", RequirementsH: "req1"}

func newInstaller(t *testing.T, opts Options) (*Installer, *simPlatform) {
	t.Helper()
	t.Setenv("SIM_ROOT", t.TempDir())
	t.Setenv("SIM_FAST", "1")
	RetryDelay = 0
	p := NewPlatform().(*simPlatform)
	if opts.InstallDir == "" {
		opts.InstallDir = filepath.Join(t.TempDir(), "Invoice Processor")
	}
	if opts.Port == 0 {
		opts.Port = 8000
	}
	in := &Installer{P: p, Payload: fakePayload(t), Opts: opts, Prog: NewProgress(InstallSteps(opts.RapidOCR), nil), Man: testMan, TempDir: t.TempDir(), Exe: filepath.Join(opts.InstallDir, LauncherName)}
	return in, p
}

func stepState(in *Installer, id string) string {
	for _, s := range in.Prog.Snapshot(0).Steps {
		if s.ID == id {
			return s.State
		}
	}
	return ""
}

func TestFullInstall(t *testing.T) {
	in, p := newInstaller(t, Options{DesktopShortcut: true, RapidOCR: true})
	if err := in.Install(context.Background()); err != nil {
		t.Fatalf("install failed: %v\nlog:\n%s", err, strings.Join(in.Prog.Snapshot(0).Log, "\n"))
	}
	d := in.Opts.InstallDir
	for _, f := range []string{Marker, ConfigFile, StateFile, LauncherName, "app/backend/app/main.py", "app/frontend/dist/index.html", "python/python.exe", "tesseract/tesseract.exe", "tesseract/tessdata/eng.traineddata", "poppler/poppler-24/Library/bin/pdftoppm.exe"} {
		if _, err := os.Stat(filepath.Join(d, f)); err != nil {
			t.Errorf("missing %s", f)
		}
	}
	var cfg Config
	if err := ReadJSON(filepath.Join(d, ConfigFile), &cfg); err != nil {
		t.Fatal(err)
	}
	if cfg.PopplerPath != filepath.Join(d, "poppler", "poppler-24", "Library", "bin") {
		t.Errorf("poppler path %q", cfg.PopplerPath)
	}
	if cfg.Port != 8000 || cfg.DataDir == "" || !strings.HasPrefix(cfg.TessdataDir, d) {
		t.Errorf("config %+v", cfg)
	}
	for _, f := range []string{AppName + ".lnk", "Stop " + AppName + ".lnk", "Uninstall " + AppName + ".lnk"} {
		if _, err := os.Stat(filepath.Join(p.StartMenuDir(), f)); err != nil {
			t.Errorf("missing start menu shortcut %s", f)
		}
	}
	if _, err := os.Stat(filepath.Join(p.DesktopDir(), AppName+".lnk")); err != nil {
		t.Error("missing desktop shortcut")
	}
	if dir, ver := p.ExistingInstall(); dir != d || ver != Version {
		t.Errorf("uninstall entry %q %q", dir, ver)
	}
	snap := in.Prog.Snapshot(0)
	if snap.State != "done" || snap.Percent != 100 {
		t.Errorf("state %s %.1f", snap.State, snap.Percent)
	}
	for _, s := range snap.Steps {
		want := Done
		if s.ID == "stop" {
			want = Skipped // nothing to stop on a fresh install
		}
		if s.State != want {
			t.Errorf("step %s ended %s, want %s", s.ID, s.State, want)
		}
	}
	// the exact commands that would run on Windows
	actions, _ := os.ReadFile(filepath.Join(p.root, "sim-actions.log"))
	log := string(actions)
	for _, want := range []string{"/S /D=" + filepath.Join(d, "tesseract"), "-m pip install", "-r " + filepath.Join(d, "app", "backend", "requirements.txt"), "rapidocr-onnxruntime", "grant Users modify"} {
		if !strings.Contains(log, want) {
			t.Errorf("expected action %q in:\n%s", want, log)
		}
	}
}

func TestOptionalPartsAreSkipped(t *testing.T) {
	in, p := newInstaller(t, Options{})
	if err := in.Install(context.Background()); err != nil {
		t.Fatal(err)
	}
	if stepState(in, "rapid") != "" {
		t.Errorf("the RapidOCR step must not be listed when it was not selected")
	}
	if _, err := os.Stat(filepath.Join(p.DesktopDir(), AppName+".lnk")); err == nil {
		t.Error("desktop shortcut created although not requested")
	}
}

func TestUpdateSkipsSlowPartsAndKeepsData(t *testing.T) {
	in, p := newInstaller(t, Options{})
	if err := in.Install(context.Background()); err != nil {
		t.Fatal(err)
	}
	data := filepath.Join(p.DataRoot(), "data", "documents.json")
	os.MkdirAll(filepath.Dir(data), 0o755)
	os.WriteFile(data, []byte("precious"), 0o644)

	in2 := &Installer{P: p, Payload: fakePayload(t), Opts: in.Opts, Prog: NewProgress(InstallSteps(false), nil), Man: testMan, TempDir: t.TempDir()}
	if err := in2.Install(context.Background()); err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"python", "deps", "tesseract"} {
		if stepState(in2, id) != Skipped {
			t.Errorf("%s should be skipped on update, was %s", id, stepState(in2, id))
		}
	}
	if stepState(in2, "stop") != Done || stepState(in2, "app") != Done {
		t.Error("an update must stop the running copy and refresh the app files")
	}
	if b, _ := os.ReadFile(data); string(b) != "precious" {
		t.Error("user data was touched by the update")
	}
	// a new Python build forces a pip reinstall too
	in3 := &Installer{P: p, Payload: fakePayload(t), Opts: in.Opts, Prog: NewProgress(InstallSteps(false), nil), Man: Manifest{PythonSig: "py2", TesseractSig: "tess1", RequirementsH: "req1"}, TempDir: t.TempDir()}
	if err := in3.Install(context.Background()); err != nil {
		t.Fatal(err)
	}
	if stepState(in3, "python") != Done || stepState(in3, "deps") != Done {
		t.Errorf("python/deps should rerun: %s %s", stepState(in3, "python"), stepState(in3, "deps"))
	}
}

func TestPipFailureThenRetrySucceeds(t *testing.T) {
	t.Setenv("SIM_FAIL", "deps:3")
	in, _ := newInstaller(t, Options{})
	err := in.Install(context.Background())
	if err == nil || !strings.Contains(err.Error(), "internet") {
		t.Fatalf("expected a helpful network error, got %v", err)
	}
	snap := in.Prog.Snapshot(0)
	if snap.State != "failed" || stepState(in, "deps") != Failed {
		t.Fatalf("state %s / deps %s", snap.State, stepState(in, "deps"))
	}
	if stepState(in, "tesseract") != Pending {
		t.Error("steps after the failure must not run")
	}
	if n := strings.Count(strings.Join(snap.Log, "\n"), "attempt"); n != 3 {
		t.Errorf("expected 3 attempts, saw %d", n)
	}
	// the user presses Retry: same installer data, fresh progress; the earlier steps are skipped/redone cleanly
	in.Prog = NewProgress(InstallSteps(true), nil)
	if err := in.Install(context.Background()); err != nil {
		t.Fatalf("retry failed: %v", err)
	}
	if in.Prog.Snapshot(0).State != "done" {
		t.Error("retry should finish")
	}
}

func TestSelfTestFailureIsReportedWithHint(t *testing.T) {
	t.Setenv("SIM_FAIL", "verify:1")
	in, _ := newInstaller(t, Options{})
	err := in.Install(context.Background())
	if err == nil || !strings.Contains(err.Error(), "self-test failed") || !strings.Contains(err.Error(), "Visual C++") {
		t.Fatalf("got %v", err)
	}
}

func TestTesseractFailure(t *testing.T) {
	t.Setenv("SIM_FAIL", "tesseract:1")
	in, _ := newInstaller(t, Options{})
	err := in.Install(context.Background())
	if err == nil || !strings.Contains(err.Error(), "Tesseract installer failed") {
		t.Fatalf("got %v", err)
	}
}

func TestMissingVCRuntimeIsInstalled(t *testing.T) {
	t.Setenv("SIM_NO_VC", "1")
	in, p := newInstaller(t, Options{})
	if err := in.Install(context.Background()); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(filepath.Join(p.root, "sim-actions.log")); !strings.Contains(string(b), "install vc runtime") {
		t.Error("VC++ runtime install was not attempted")
	}
}

func TestRefusesForeignFolderAndBadInput(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "mine")
	os.MkdirAll(dir, 0o755)
	os.WriteFile(filepath.Join(dir, "important.docx"), []byte("x"), 0o644)
	in, _ := newInstaller(t, Options{InstallDir: dir})
	err := in.Install(context.Background())
	if err == nil || !strings.Contains(err.Error(), "already contains other files") {
		t.Fatalf("got %v", err)
	}
	if _, e := os.Stat(filepath.Join(dir, "important.docx")); e != nil {
		t.Fatal("foreign file was damaged")
	}
	in2, _ := newInstaller(t, Options{InstallDir: "relative"})
	if err := in2.Install(context.Background()); err == nil {
		t.Fatal("relative path accepted")
	}
	in3, _ := newInstaller(t, Options{Port: 80})
	if err := in3.Install(context.Background()); err == nil {
		t.Fatal("privileged port accepted")
	}
}

func TestUninstall(t *testing.T) {
	for _, keep := range []bool{true, false} {
		in, p := newInstaller(t, Options{DesktopShortcut: true})
		if err := in.Install(context.Background()); err != nil {
			t.Fatal(err)
		}
		os.MkdirAll(filepath.Join(p.DataRoot(), "data"), 0o755)
		os.WriteFile(filepath.Join(p.DataRoot(), "data", "d.json"), []byte("x"), 0o644)
		un := &Installer{P: p, Opts: Options{InstallDir: in.Opts.InstallDir, KeepData: keep}, Prog: NewProgress(UninstallSteps(), nil), Exe: filepath.Join(in.Opts.InstallDir, LauncherName)}
		if err := un.Uninstall(context.Background()); err != nil {
			t.Fatalf("uninstall: %v", err)
		}
		if _, err := os.Stat(in.Opts.InstallDir); err == nil {
			t.Error("install dir should be gone (the running exe is removed after exit)")
		}
		if _, err := os.Stat(p.StartMenuDir()); err == nil {
			t.Error("start menu folder should be gone")
		}
		if dir, _ := p.ExistingInstall(); dir != "" {
			t.Error("Apps & features entry should be gone")
		}
		_, dataErr := os.Stat(filepath.Join(p.DataRoot(), "data", "d.json"))
		if keep && dataErr != nil {
			t.Error("data must be kept")
		}
		if !keep && dataErr == nil {
			t.Error("data must be deleted when asked")
		}
		if un.Prog.Snapshot(0).State != "done" {
			t.Error("state")
		}
	}
}

func TestUninstallRefusesFolderWithoutMarker(t *testing.T) {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "keep.txt"), []byte("x"), 0o644)
	_, p := newInstaller(t, Options{})
	un := &Installer{P: p, Opts: Options{InstallDir: dir}, Prog: NewProgress(UninstallSteps(), nil)}
	if err := un.Uninstall(context.Background()); err == nil {
		t.Fatal("must refuse")
	}
	if _, e := os.Stat(filepath.Join(dir, "keep.txt")); e != nil {
		t.Fatal("deleted a folder that is not an install")
	}
}
