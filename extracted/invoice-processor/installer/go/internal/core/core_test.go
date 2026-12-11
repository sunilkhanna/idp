package core

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/fstest"
)

func targz(t *testing.T, files map[string]string, dirs ...string) []byte {
	t.Helper()
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	tw := tar.NewWriter(gz)
	for _, d := range dirs {
		tw.WriteHeader(&tar.Header{Name: d, Typeflag: tar.TypeDir, Mode: 0o755})
	}
	for name, body := range files {
		if err := tw.WriteHeader(&tar.Header{Name: name, Typeflag: tar.TypeReg, Mode: 0o644, Size: int64(len(body))}); err != nil {
			t.Fatal(err)
		}
		tw.Write([]byte(body))
	}
	tw.Close()
	gz.Close()
	return buf.Bytes()
}

func TestExtractTarGz(t *testing.T) {
	fsys := fstest.MapFS{"a.tar.gz": {Data: targz(t, map[string]string{"top/x.txt": "hello", "top/sub/y.txt": "world"}, "top/")}}
	dest := t.TempDir()
	var fracs []float64
	n, err := ExtractTarGz(fsys, "a.tar.gz", dest, func(f float64, _ string) { fracs = append(fracs, f) })
	if err != nil || n != 2 {
		t.Fatalf("n=%d err=%v", n, err)
	}
	if b, _ := os.ReadFile(filepath.Join(dest, "top", "sub", "y.txt")); string(b) != "world" {
		t.Fatalf("content %q", b)
	}
	if len(fracs) == 0 || fracs[len(fracs)-1] != 1 {
		t.Fatalf("progress must end at 1: %v", fracs)
	}
}

func TestExtractRejectsPathTraversal(t *testing.T) {
	for _, bad := range []string{"../evil.txt", "a/../../evil.txt", "/abs/evil.txt"} {
		fsys := fstest.MapFS{"a.tar.gz": {Data: targz(t, map[string]string{bad: "x"})}}
		dest := filepath.Join(t.TempDir(), "d")
		os.MkdirAll(dest, 0o755)
		_, err := ExtractTarGz(fsys, "a.tar.gz", dest, nil)
		if bad == "/abs/evil.txt" {
			// leading slashes are stripped and the file lands INSIDE dest: safe
			if err != nil {
				t.Fatalf("%s: %v", bad, err)
			}
			if _, e := os.Stat(filepath.Join(dest, "abs", "evil.txt")); e != nil {
				t.Fatalf("absolute entry should be confined to dest: %v", e)
			}
			continue
		}
		if err == nil || !strings.Contains(err.Error(), "unsafe path") {
			t.Fatalf("%s should be rejected, got %v", bad, err)
		}
		if _, e := os.Stat(filepath.Join(filepath.Dir(dest), "evil.txt")); e == nil {
			t.Fatalf("%s escaped the destination", bad)
		}
	}
}

func TestExtractMissingArchive(t *testing.T) {
	if _, err := ExtractTarGz(fstest.MapFS{}, "nope.tar.gz", t.TempDir(), nil); err == nil || !strings.Contains(err.Error(), "payload is missing") {
		t.Fatalf("got %v", err)
	}
}

func TestProgressWeights(t *testing.T) {
	p := NewProgress([]StepInfo{{ID: "a", Title: "A", Weight: 1}, {ID: "b", Title: "B", Weight: 3}}, nil)
	p.Start()
	p.Begin("a")
	p.Complete("")
	if got := p.Snapshot(0).Percent; got != 25 {
		t.Fatalf("after a: %v", got)
	}
	p.Begin("b")
	p.Frac(0.5)
	if got := p.Snapshot(0).Percent; got != 62.5 {
		t.Fatalf("half of b: %v", got)
	}
	p.Frac(0.2) // never moves backwards
	if got := p.Snapshot(0).Percent; got != 62.5 {
		t.Fatalf("progress went backwards: %v", got)
	}
	p.Skip("not needed")
	snap := p.Snapshot(0)
	if snap.Percent != 100 || snap.Steps[1].State != Skipped {
		t.Fatalf("%+v", snap)
	}
	p.Finish()
	// log windowing
	all := p.Snapshot(0)
	tail := p.Snapshot(all.LogNext - 1)
	if len(tail.Log) != 1 {
		t.Fatalf("since should return only new lines: %v", tail.Log)
	}
}

func TestProgressFailure(t *testing.T) {
	p := NewProgress([]StepInfo{{ID: "a", Title: "A", Weight: 1}}, nil)
	p.Start()
	p.Begin("a")
	p.Fail(os.ErrPermission)
	s := p.Snapshot(0)
	if s.State != "failed" || s.Steps[0].State != Failed || !strings.Contains(s.Error, "permission") {
		t.Fatalf("%+v", s)
	}
}

func TestValidateDir(t *testing.T) {
	cases := map[string]bool{"": false, "relative/path": false, "/": false, "/opt/invoice": true}
	for in, ok := range cases {
		if err := ValidateDir(in); (err == nil) != ok {
			t.Errorf("ValidateDir(%q) = %v, want ok=%v", in, err, ok)
		}
	}
	if ValidatePort(80) == nil || ValidatePort(70000) == nil || ValidatePort(8000) != nil {
		t.Error("port validation")
	}
}

func TestNormalizeConfigEnv(t *testing.T) {
	c := Config{DataDir: "D", FrontendDist: "F", TesseractCmd: "T", TessdataDir: "TD", PopplerPath: "P"}
	joined := strings.Join(c.Env(), "|")
	for _, want := range []string{"DATA_DIR=D", "FRONTEND_DIST=F", "TESSERACT_CMD=T", "TESSDATA_PREFIX=TD", "POPPLER_PATH=P"} {
		if !strings.Contains(joined, want) {
			t.Errorf("missing %s in %s", want, joined)
		}
	}
}
