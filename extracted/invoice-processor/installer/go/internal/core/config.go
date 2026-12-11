package core

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

const (
	AppName      = "Invoice Processor"
	Marker       = ".invoice-processor-install" // present in every install dir; uninstall refuses to delete a folder without it
	ConfigFile   = "config.json"
	StateFile    = "state.json"
	LauncherName = "InvoiceProcessor.exe"
	MinFreeBytes = 1_500_000_000
)

// Options are what the user chooses on the first screen.
type Options struct {
	InstallDir      string `json:"installDir"`
	Port            int    `json:"port"`
	DesktopShortcut bool   `json:"desktopShortcut"`
	RapidOCR        bool   `json:"rapidocr"`
	KeepData        bool   `json:"keepData"` // uninstall only
}

// Manifest ships inside the installer; build.py writes it.
type Manifest struct {
	Version        string `json:"version"`
	Python         string `json:"python"`
	PythonSig      string `json:"pythonSig"`
	TesseractSig   string `json:"tesseractSig"`
	PopplerSig     string `json:"popplerSig"`
	RequirementsH  string `json:"requirementsHash"`
	HasWheels      bool   `json:"hasWheels"`
	TrialPageLimit int    `json:"trialPageLimit"` // 0 = unlimited; baked in at build time with build.py --trial-pages
}

// Config is read by the launcher at every start.
type Config struct {
	Version        string `json:"version"`
	InstallDir     string `json:"installDir"`
	Port           int    `json:"port"`
	DataDir        string `json:"dataDir"`
	LogDir         string `json:"logDir"`
	Python         string `json:"python"`
	BackendDir     string `json:"backendDir"`
	FrontendDist   string `json:"frontendDist"`
	TesseractCmd   string `json:"tesseractCmd"`
	TessdataDir    string `json:"tessdataDir"`
	PopplerPath    string `json:"popplerPath"`
	StartMenuDir   string `json:"startMenuDir"`
	DesktopLink    string `json:"desktopLink"`
	DataRoot       string `json:"dataRoot"`
	TrialPageLimit int    `json:"trialPageLimit"`
}

// State remembers what is already installed so an update can skip the slow parts.
type State struct {
	Version      string `json:"version"`
	PythonSig    string `json:"pythonSig"`
	RequirementH string `json:"requirementsHash"`
	TesseractSig string `json:"tesseractSig"`
	Rapid        bool   `json:"rapid"`
}

func (c Config) Env() []string {
	env := []string{
		"DATA_DIR=" + c.DataDir,
		"FRONTEND_DIST=" + c.FrontendDist,
		"TESSERACT_CMD=" + c.TesseractCmd,
		"TESSDATA_PREFIX=" + c.TessdataDir,
		"POPPLER_PATH=" + c.PopplerPath,
		"PYTHONUTF8=1",
		"PYTHONDONTWRITEBYTECODE=1",
	}
	if c.TrialPageLimit > 0 {
		env = append(env, fmt.Sprintf("TRIAL_PAGE_LIMIT=%d", c.TrialPageLimit))
	}
	return env
}

func ReadJSON(path string, v any) error {
	b, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(b, v)
}

func WriteJSON(path string, v any) error {
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, b, 0o644)
}

// ValidateDir rejects install folders that would be dangerous or pointless to use.
func ValidateDir(dir string) error {
	dir = strings.TrimSpace(dir)
	if dir == "" {
		return fmt.Errorf("Choose a folder to install into.")
	}
	if !filepath.IsAbs(dir) {
		return fmt.Errorf("The install folder must be a full path such as C:\\Program Files\\Invoice Processor.")
	}
	clean := filepath.Clean(dir)
	if filepath.Dir(clean) == clean {
		return fmt.Errorf("Do not install into the root of a drive. Add a folder name, for example %s", filepath.Join(clean, "InvoiceProcessor"))
	}
	if strings.ContainsAny(clean[len(filepath.VolumeName(clean)):], "<>\"|?*") {
		return fmt.Errorf("The folder name contains characters Windows does not allow.")
	}
	if len(clean) > 150 {
		return fmt.Errorf("That path is too long (%d characters). Use a shorter folder.", len(clean))
	}
	return nil
}

func ValidatePort(p int) error {
	if p < 1024 || p > 65535 {
		return fmt.Errorf("The port must be between 1024 and 65535.")
	}
	return nil
}
