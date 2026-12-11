package core

import (
	"context"
	"time"
)

// Platform is everything the installer needs from the operating system. Windows has the real implementation;
// everything else gets a simulation that records what it WOULD do, so the whole flow can be tested anywhere.
type Platform interface {
	Name() string
	IsAdmin() bool
	Relaunch(args []string) error         // restart this program elevated (UAC prompt)
	FreeSpace(dir string) (uint64, error) // bytes available on the drive that holds dir
	Run(ctx context.Context, cmd Cmd, line func(string)) error
	RunTesseractSetup(ctx context.Context, exe, dir string, tick func(elapsed time.Duration)) error
	HasVCRuntime() bool
	InstallVCRuntime(ctx context.Context, line func(string)) error
	StopApp(dir string) error // end any running copy of the app under dir
	CreateShortcut(s Shortcut) error
	RemoveShortcutDir(dir string) error
	RegisterUninstall(u UninstallEntry) error
	UnregisterUninstall() error
	ExistingInstall() (dir, version string)
	GrantUsersModify(dir string) error
	StartMenuDir() string
	DesktopDir() string
	DataRoot() string
	DefaultInstallDir() string
	OpenAppWindow(url string) error // app-style browser window for the setup UI
	LaunchUnelevated(path string, args ...string) error
	PickFolder(start string) (string, error)
	RemoveLater(dir, exe string) error // delete dir (and the running exe) after this process has exited
	ShowMessage(title, text string)
}

// Cmd describes a child process.
type Cmd struct {
	Dir  string
	Env  []string // extra KEY=VALUE entries
	Name string
	Args []string
}

type Shortcut struct {
	Path, Target, Args, WorkDir, Description, Icon string
}

type UninstallEntry struct {
	Dir, Version, Exe string
	SizeKB            int
}
