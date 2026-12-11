//go:build windows

package core

import (
	"bufio"
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

const (
	createNoWindow = 0x08000000
	detached       = 0x00000008
	newProcGroup   = 0x00000200
)

type winPlatform struct{}

func NewPlatform() Platform { return winPlatform{} }

func (winPlatform) Name() string { return "Windows" }

func (winPlatform) IsAdmin() bool {
	f, err := os.Open(`\\.\PHYSICALDRIVE0`) // only an elevated process may open the raw disk
	if err != nil {
		return false
	}
	f.Close()
	return true
}

func q(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" } // PowerShell single-quoted string

func hidden() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}
}

// ps runs a PowerShell snippet and returns its combined output.
func ps(script string, sta bool) (string, error) {
	args := []string{"-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"}
	if sta {
		args = append(args, "-STA")
	}
	cmd := exec.Command("powershell.exe", append(args, "-Command", script)...)
	cmd.SysProcAttr = hidden()
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &out
	err := cmd.Run()
	return strings.TrimSpace(out.String()), err
}

func (w winPlatform) Relaunch(args []string) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	args = append(append([]string{}, args...), "--elevated") // the elevated copy never asks again, even if IsAdmin() misjudges
	quoted := make([]string, len(args))
	for i, a := range args {
		quoted[i] = q(a)
	}
	script := "Start-Process -FilePath " + q(exe) + " -Verb RunAs"
	if len(args) > 0 {
		script += " -ArgumentList @(" + strings.Join(quoted, ",") + ")"
	}
	out, err := ps(script, false)
	if err != nil {
		return fmt.Errorf("Setup needs administrator permission to install. %s", out)
	}
	return nil
}

func (winPlatform) FreeSpace(dir string) (uint64, error) {
	for dir != "" {
		if _, err := os.Stat(dir); err == nil {
			break
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			break
		}
		dir = parent
	}
	p, err := syscall.UTF16PtrFromString(dir)
	if err != nil {
		return 0, err
	}
	var avail, total, free uint64
	k := syscall.NewLazyDLL("kernel32.dll").NewProc("GetDiskFreeSpaceExW")
	r, _, e := k.Call(uintptr(unsafe.Pointer(p)), uintptr(unsafe.Pointer(&avail)), uintptr(unsafe.Pointer(&total)), uintptr(unsafe.Pointer(&free)))
	if r == 0 {
		return 0, e
	}
	return avail, nil
}

// lineSplit splits on \n and \r so tools that redraw a progress line still produce readable log lines.
func lineSplit(data []byte, atEOF bool) (int, []byte, error) {
	if i := bytes.IndexAny(data, "\r\n"); i >= 0 {
		return i + 1, data[:i], nil
	}
	if atEOF && len(data) > 0 {
		return len(data), data, nil
	}
	return 0, nil, nil
}

func (winPlatform) Run(ctx context.Context, c Cmd, line func(string)) error {
	cmd := exec.CommandContext(ctx, c.Name, c.Args...)
	cmd.Dir = c.Dir
	cmd.Env = append(os.Environ(), c.Env...)
	cmd.SysProcAttr = hidden()
	pr, pw, err := os.Pipe()
	if err != nil {
		return err
	}
	cmd.Stdout, cmd.Stderr = pw, pw
	if err := cmd.Start(); err != nil {
		pw.Close()
		pr.Close()
		return fmt.Errorf("cannot start %s: %w", filepath.Base(c.Name), err)
	}
	pw.Close()
	sc := bufio.NewScanner(pr)
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	sc.Split(lineSplit)
	for sc.Scan() {
		line(sc.Text())
	}
	pr.Close()
	if err := cmd.Wait(); err != nil {
		return fmt.Errorf("%s exited with an error (%v)", filepath.Base(c.Name), err)
	}
	return nil
}

func (winPlatform) RunTesseractSetup(ctx context.Context, exe, dir string, tick func(time.Duration)) error {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, exe)
	// NSIS wants /D= last, unquoted, even when the path contains spaces, so the command line is given verbatim.
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CmdLine: fmt.Sprintf(`"%s" /S /D=%s`, exe, dir)}
	if err := cmd.Start(); err != nil {
		return err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	start := time.Now()
	t := time.NewTicker(500 * time.Millisecond)
	defer t.Stop()
	for {
		select {
		case err := <-done:
			return err
		case <-t.C:
			tick(time.Since(start))
		}
	}
}

func (winPlatform) HasVCRuntime() bool {
	sys := filepath.Join(os.Getenv("SystemRoot"), "System32")
	for _, f := range []string{"vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"} {
		if _, err := os.Stat(filepath.Join(sys, f)); err != nil {
			return false
		}
	}
	return true
}

func (winPlatform) InstallVCRuntime(ctx context.Context, line func(string)) error {
	const url = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
	line("Downloading " + url)
	req, _ := http.NewRequestWithContext(ctx, "GET", url, nil)
	resp, err := (&http.Client{Timeout: 10 * time.Minute}).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("download failed: HTTP %d", resp.StatusCode)
	}
	tmp := filepath.Join(os.TempDir(), "vc_redist.x64.exe")
	f, err := os.Create(tmp)
	if err != nil {
		return err
	}
	if _, err := io.Copy(f, resp.Body); err != nil {
		f.Close()
		return err
	}
	f.Close()
	defer os.Remove(tmp)
	cmd := exec.CommandContext(ctx, tmp, "/install", "/quiet", "/norestart")
	cmd.SysProcAttr = hidden()
	err = cmd.Run()
	if ee, ok := err.(*exec.ExitError); ok && (ee.ExitCode() == 3010 || ee.ExitCode() == 1638) {
		return nil // reboot pending / newer version already present: both fine
	}
	return err
}

func (winPlatform) StopApp(dir string) error {
	script := fmt.Sprintf(`Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith(%s, [System.StringComparison]::OrdinalIgnoreCase) -and $_.ProcessId -ne %d } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`,
		q(strings.TrimRight(dir, `\`)+`\`), os.Getpid())
	_, err := ps(script, false)
	time.Sleep(700 * time.Millisecond)
	return err
}

func (winPlatform) CreateShortcut(s Shortcut) error {
	script := fmt.Sprintf(`$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s); $s.TargetPath=%s; $s.Arguments=%s; $s.WorkingDirectory=%s; $s.Description=%s; $s.IconLocation=%s; $s.Save()`,
		q(s.Path), q(s.Target), q(s.Args), q(s.WorkDir), q(s.Description), q(s.Icon+",0"))
	if out, err := ps(script, false); err != nil {
		return fmt.Errorf("%v: %s", err, out)
	}
	return nil
}

func (winPlatform) RemoveShortcutDir(dir string) error { return os.RemoveAll(dir) }

const uninstKey = `HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\InvoiceProcessor`

func (winPlatform) RegisterUninstall(u UninstallEntry) error {
	script := fmt.Sprintf(`$k=%s; New-Item -Path $k -Force | Out-Null;
Set-ItemProperty $k DisplayName %s; Set-ItemProperty $k DisplayVersion %s; Set-ItemProperty $k Publisher 'Invoice Processor';
Set-ItemProperty $k InstallLocation %s; Set-ItemProperty $k DisplayIcon %s; Set-ItemProperty $k UninstallString %s;
Set-ItemProperty $k NoModify 1 -Type DWord; Set-ItemProperty $k NoRepair 1 -Type DWord; Set-ItemProperty $k EstimatedSize %d -Type DWord`,
		q(uninstKey), q(AppName), q(u.Version), q(u.Dir), q(u.Exe), q(`"`+u.Exe+`" --uninstall`), u.SizeKB)
	if out, err := ps(script, false); err != nil {
		return fmt.Errorf("%v: %s", err, out)
	}
	return nil
}

func (winPlatform) UnregisterUninstall() error {
	_, err := ps(`Remove-Item -Path `+q(uninstKey)+` -Recurse -Force -ErrorAction SilentlyContinue`, false)
	return err
}

func (winPlatform) ExistingInstall() (string, string) {
	out, err := ps(`$p=Get-ItemProperty `+q(uninstKey)+` -ErrorAction SilentlyContinue; if($p){ $p.InstallLocation + '|' + $p.DisplayVersion }`, false)
	if err != nil || !strings.Contains(out, "|") {
		return "", ""
	}
	parts := strings.SplitN(strings.TrimSpace(out), "|", 2)
	return parts[0], parts[1]
}

func (winPlatform) GrantUsersModify(dir string) error {
	cmd := exec.Command("icacls", dir, "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/C", "/Q")
	cmd.SysProcAttr = hidden()
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("%v: %s", err, strings.TrimSpace(string(out)))
	}
	return nil
}

func env(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

func (winPlatform) StartMenuDir() string {
	return filepath.Join(env("ProgramData", `C:\ProgramData`), `Microsoft\Windows\Start Menu\Programs`, AppName)
}
func (winPlatform) DesktopDir() string {
	return filepath.Join(env("PUBLIC", `C:\Users\Public`), "Desktop")
}
func (winPlatform) DataRoot() string {
	return filepath.Join(env("ProgramData", `C:\ProgramData`), "InvoiceProcessor")
}
func (winPlatform) DefaultInstallDir() string {
	return filepath.Join(env("ProgramFiles", `C:\Program Files`), AppName)
}

func (winPlatform) OpenAppWindow(url string) error {
	pf86, pf := env("ProgramFiles(x86)", `C:\Program Files (x86)`), env("ProgramFiles", `C:\Program Files`)
	local := os.Getenv("LocalAppData")
	browsers := []string{
		filepath.Join(pf86, `Microsoft\Edge\Application\msedge.exe`),
		filepath.Join(pf, `Microsoft\Edge\Application\msedge.exe`),
		filepath.Join(pf, `Google\Chrome\Application\chrome.exe`),
		filepath.Join(pf86, `Google\Chrome\Application\chrome.exe`),
		filepath.Join(local, `Google\Chrome\Application\chrome.exe`),
	}
	profile := filepath.Join(os.TempDir(), "invoice-processor-setup-ui")
	for _, b := range browsers {
		if _, err := os.Stat(b); err != nil {
			continue
		}
		// own profile: never collides with a browser the user already has open (that one is not elevated)
		cmd := exec.Command(b, "--app="+url, "--window-size=900,740", "--no-first-run", "--no-default-browser-check", "--user-data-dir="+profile)
		if err := cmd.Start(); err == nil {
			return nil
		}
	}
	return exec.Command("explorer.exe", url).Start() // default browser, always works
}

func (winPlatform) LaunchUnelevated(path string, _ ...string) error {
	return exec.Command("explorer.exe", path).Start() // explorer starts it with the normal user token, not the installer's admin token
}

func (winPlatform) PickFolder(start string) (string, error) {
	script := `Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description='Choose where to install Invoice Processor'; $d.SelectedPath=` + q(start) + `; if($d.ShowDialog() -eq 'OK'){ $d.SelectedPath }`
	out, err := ps(script, true)
	return strings.TrimSpace(out), err
}

func (winPlatform) RemoveLater(dir, exe string) error {
	script := fmt.Sprintf(`ping 127.0.0.1 -n 4 >nul & del /f /q "%s" & rmdir /s /q "%s"`, exe, dir)
	cmd := exec.Command("cmd.exe")
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CmdLine: `cmd.exe /c ` + script, CreationFlags: createNoWindow | detached | newProcGroup}
	return cmd.Start()
}

func (winPlatform) ShowMessage(title, text string) {
	_, _ = ps(`Add-Type -AssemblyName PresentationFramework; [void][System.Windows.MessageBox]::Show(`+q(text)+`,`+q(title)+`)`, false)
}
