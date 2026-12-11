// Setup is the one-file Windows installer: double-click it, follow the progress window.
//
//	Setup.exe                 interactive (progress window)
//	Setup.exe /S              silent install with defaults; log in %TEMP%\InvoiceProcessor-Setup.log
//	Setup.exe /S /D=D:\Apps\InvoiceProcessor --port=8080 --no-desktop-shortcut --rapidocr
package main

import (
	"context"
	"embed"
	"encoding/json"
	"flag"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"invoiceproc/installer/internal/core"
	"invoiceproc/installer/internal/web"
)

//go:embed payload
var embedded embed.FS

// normalize turns Windows-style switches (/S, /D=path) into flags.
func normalize(args []string) []string {
	out := make([]string, 0, len(args))
	for _, a := range args {
		switch {
		case strings.EqualFold(a, "/S"), strings.EqualFold(a, "/silent"), strings.EqualFold(a, "/quiet"):
			out = append(out, "--silent")
		case len(a) > 3 && strings.EqualFold(a[:3], "/D="):
			out = append(out, "--dir="+strings.Trim(a[3:], `"`))
		default:
			out = append(out, a)
		}
	}
	return out
}

func readManifest(payload fs.FS) (m core.Manifest, err error) {
	b, err := fs.ReadFile(payload, "manifest.json")
	if err != nil {
		return m, fmt.Errorf("this installer is damaged (manifest.json is missing)")
	}
	return m, json.Unmarshal(b, &m)
}

func main() {
	args := normalize(os.Args[1:])
	fl := flag.NewFlagSet("setup", flag.ContinueOnError)
	fl.SetOutput(os.Stderr)
	silent := fl.Bool("silent", false, "install without a window")
	dir := fl.String("dir", "", "install folder")
	port := fl.Int("port", 8000, "port the app listens on")
	noDesktop := fl.Bool("no-desktop-shortcut", false, "do not create a desktop shortcut")
	rapid := fl.Bool("rapidocr", false, "also install the RapidOCR engine")
	noElevate := fl.Bool("no-elevate", false, "do not ask for administrator permission")
	elevated := fl.Bool("elevated", false, "internal: this copy was started with administrator permission")
	logPath := fl.String("log", filepath.Join(os.TempDir(), "InvoiceProcessor-Setup.log"), "log file")
	version := fl.Bool("version", false, "print the version")
	if err := fl.Parse(args); err != nil {
		os.Exit(2)
	}
	if *version {
		fmt.Println(core.Version)
		return
	}
	p := core.NewPlatform()
	if !*noElevate && !*elevated && !p.IsAdmin() {
		if err := p.Relaunch(args); err != nil {
			p.ShowMessage("Invoice Processor Setup", err.Error())
			os.Exit(1)
		}
		return
	}
	payload, err := fs.Sub(embedded, "payload")
	if err != nil {
		p.ShowMessage("Invoice Processor Setup", err.Error())
		os.Exit(1)
	}
	man, err := readManifest(payload)
	if err != nil {
		p.ShowMessage("Invoice Processor Setup", err.Error())
		os.Exit(1)
	}
	exe, _ := os.Executable()
	_ = os.Remove(*logPath)

	if *silent {
		os.Exit(runSilent(p, payload, man, core.Options{
			InstallDir: *dir, Port: *port, DesktopShortcut: !*noDesktop, RapidOCR: *rapid,
		}, *logPath))
	}
	srv := &web.Server{Mode: "install", P: p, Payload: payload, Man: man, Exe: exe, LogPath: *logPath}
	if _, err := srv.Serve(); err != nil {
		os.Exit(1)
	}
}

func runSilent(p core.Platform, payload fs.FS, man core.Manifest, o core.Options, logPath string) int {
	if o.InstallDir == "" {
		if d, _ := p.ExistingInstall(); d != "" {
			o.InstallDir = d
		} else {
			o.InstallDir = p.DefaultInstallDir()
		}
	}
	f, _ := os.OpenFile(logPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	prog := core.NewProgress(core.InstallSteps(o.RapidOCR), func(l string) {
		fmt.Println(l)
		if f != nil {
			fmt.Fprintln(f, l)
		}
	})
	tmp, _ := os.MkdirTemp("", "invoice-processor-setup-")
	defer os.RemoveAll(tmp)
	in := &core.Installer{P: p, Payload: payload, Opts: o, Prog: prog, Man: man, TempDir: tmp}
	if err := in.Install(context.Background()); err != nil {
		return 1
	}
	return 0
}
