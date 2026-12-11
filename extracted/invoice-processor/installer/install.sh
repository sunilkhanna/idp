#!/usr/bin/env bash
# One-command installer for Linux and macOS, with a progress bar.
#   ./install.sh                  install for the current user (no sudo needed except to add Tesseract/Poppler)
#   ./install.sh --prefix DIR     choose the install folder (default ~/.local/share/invoice-processor)
#   ./install.sh --trial-pages N  trial install: documents over N pages are refused (for a client to evaluate)
#   ./install.sh --uninstall      remove it (add --purge to delete your documents as well)
# Env: IP_SKIP_SYSTEM=1 skips Tesseract/Poppler installation, IP_SKIP_PIP=1 skips Python packages (for testing),
#      IP_KEEP_SOURCE=1 copies the .py source instead of compiling it to bytecode (for development).
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/invoice-processor"
BIN="${HOME}/.local/bin"
PORT=8000
UNINSTALL=0; PURGE=0; TRIAL_PAGES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2;;
    --port) PORT="$2"; shift 2;;
    --trial-pages) TRIAL_PAGES="$2"; shift 2;;
    --uninstall) UNINSTALL=1; shift;;
    --purge) PURGE=1; shift;;
    -h|--help) sed -n '2,9p' "$0"; exit 0;;
    *) echo "Unknown option: $1" >&2; exit 2;;
  esac
done

STEPS=7; N=0
bar() { # bar <percent> <label>
  local p=$1 w=34 f; f=$(( p * w / 100 ))
  printf '\r\033[K[%s%s] %3d%%  %s' "$(printf '#%.0s' $(seq 1 $f 2>/dev/null))" "$(printf '.%.0s' $(seq 1 $((w - f)) 2>/dev/null))" "$p" "$2"
}
step() { N=$((N + 1)); bar $(( (N - 1) * 100 / STEPS )) "$1"; }
log() { printf '\n  %s' "$*"; }
fail() { printf '\n\n\033[31mInstallation failed:\033[0m %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

if [ "$UNINSTALL" = 1 ]; then
  [ -f "$PREFIX/.invoice-processor-install" ] || fail "$PREFIX is not an Invoice Processor install."
  [ -x "$BIN/invoice-processor" ] && "$BIN/invoice-processor" stop >/dev/null 2>&1 || true
  rm -f "$BIN/invoice-processor" "$HOME/.local/share/applications/invoice-processor.desktop"
  rm -rf "$PREFIX"
  [ "$PURGE" = 1 ] && rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/invoice-processor-data" || true
  echo "Invoice Processor was removed.$([ "$PURGE" = 1 ] || echo ' Your documents were kept.')"; exit 0
fi

# 1 ---------------------------------------------------------------- python
step "Checking Python"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || fail "Python 3.10 or newer is required. Install it with your package manager (for example: sudo apt install python3 python3-venv)."
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || fail "Python 3.10+ is required (found $("$PY" -V))."
"$PY" -c 'import venv, ensurepip' 2>/dev/null || fail "Python's venv module is missing. On Debian/Ubuntu: sudo apt install python3-venv"

# 2 ---------------------------------------------------------------- system packages
step "Checking Tesseract and Poppler"
if [ -z "${IP_SKIP_SYSTEM:-}" ] && { ! have tesseract || ! have pdftoppm; }; then
  SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"
  log "Installing Tesseract and Poppler (may ask for your password)..."
  if   have apt-get; then $SUDO apt-get update -qq >/dev/null && $SUDO apt-get install -y -qq tesseract-ocr tesseract-ocr-eng poppler-utils >/dev/null
  elif have dnf;     then $SUDO dnf install -y -q tesseract tesseract-langpack-eng poppler-utils >/dev/null
  elif have pacman;  then $SUDO pacman -S --noconfirm --needed tesseract tesseract-data-eng poppler >/dev/null
  elif have zypper;  then $SUDO zypper -q install -y tesseract-ocr tesseract-ocr-traineddata-english poppler-tools >/dev/null
  elif have brew;    then brew install tesseract poppler >/dev/null
  else fail "Please install Tesseract OCR and Poppler (pdftoppm) with your package manager, then run this again."; fi
fi
if [ -z "${IP_SKIP_SYSTEM:-}" ]; then have tesseract && have pdftoppm || fail "Tesseract or Poppler is still missing after installation."; fi

# 3 ---------------------------------------------------------------- files
step "Copying Invoice Processor"
mkdir -p "$PREFIX/app" "$BIN"
[ -f "$PREFIX/.invoice-processor-install" ] || { [ -z "$(ls -A "$PREFIX" 2>/dev/null | grep -v '^app$' || true)" ] || fail "$PREFIX already contains other files."; }
rm -rf "$PREFIX/app/backend" "$PREFIX/app/frontend"
mkdir -p "$PREFIX/app/backend" "$PREFIX/app/frontend"
cp -r "$SRC/backend/app" "$SRC/backend/requirements.txt" "$PREFIX/app/backend/"
find "$PREFIX/app/backend" -name __pycache__ -prune -exec rm -rf {} +
if [ -z "${IP_KEEP_SOURCE:-}" ]; then
  # ship compiled bytecode, not the original source: compile with the same interpreter that will run it,
  # so the .pyc is never version-skewed, then delete the .py (a .pyc with no source alongside loads fine).
  "$PY" -m compileall -q -b -f "$PREFIX/app/backend/app" || fail "Could not compile the app."
  find "$PREFIX/app/backend/app" -name '*.py' -delete
  rm -rf "$PREFIX/app/backend/app/__pycache__"
fi
if [ ! -f "$SRC/frontend/dist/index.html" ]; then
  have npm || fail "The web UI is not built and Node.js is not installed. Run 'npm install && npm run build' in frontend/, or install Node.js."
  log "Building the web UI..."; (cd "$SRC/frontend" && npm install --silent && npm run build --silent) || fail "The web UI build failed."
fi
cp -r "$SRC/frontend/dist" "$PREFIX/app/frontend/dist"
echo "Invoice Processor" > "$PREFIX/.invoice-processor-install"

# 4 ---------------------------------------------------------------- venv
step "Creating the Python environment"
"$PY" -m venv "$PREFIX/venv"

# 5 ---------------------------------------------------------------- pip (the slow one: show its progress)
step "Installing Python libraries (needs internet)"
if [ -z "${IP_SKIP_PIP:-}" ]; then
  total=18; seen=0
  "$PREFIX/venv/bin/python" -m pip install --disable-pip-version-check --progress-bar off -r "$PREFIX/app/backend/requirements.txt" 2>&1 |
    while IFS= read -r line; do
      case "$line" in
        Collecting*) seen=$((seen + 1)); [ $seen -gt $total ] && seen=$total
                     bar $(( (N - 1) * 100 / STEPS + seen * 100 / STEPS / total )) "${line#Collecting }";;
        ERROR*) printf '\n%s' "$line" >&2;;
      esac
    done
  [ "${PIPESTATUS[0]}" -eq 0 ] || fail "Could not install the Python libraries. Check your internet connection or proxy and run this again."
fi

# 6 ---------------------------------------------------------------- launcher
step "Creating the launcher"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/invoice-processor-data"
mkdir -p "$DATA"
cat > "$BIN/invoice-processor" <<LAUNCH
#!/usr/bin/env bash
# Starts Invoice Processor (if needed) and opens it in the browser. "invoice-processor stop" stops it.
PREFIX="$PREFIX"; DATA="$DATA"; PORT="\${INVOICE_PORT:-$PORT}"
PIDFILE="\$DATA/server.pid"
if [ "\${1:-}" = stop ]; then [ -f "\$PIDFILE" ] && kill "\$(cat "\$PIDFILE")" 2>/dev/null && rm -f "\$PIDFILE" && echo stopped; exit 0; fi
up() { curl -s -o /dev/null -m 2 "http://127.0.0.1:\$PORT/api/health"; }
if ! up; then
  cd "\$PREFIX/app/backend"
  DATA_DIR="\$DATA/data" FRONTEND_DIST="\$PREFIX/app/frontend/dist" TRIAL_PAGE_LIMIT="$TRIAL_PAGES" nohup "\$PREFIX/venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port "\$PORT" >"\$DATA/server.log" 2>&1 &
  echo \$! > "\$PIDFILE"
  for _ in \$(seq 1 60); do up && break; sleep 0.5; done
fi
URL="http://localhost:\$PORT/"; echo "Invoice Processor: \$URL"
if command -v xdg-open >/dev/null; then xdg-open "\$URL" >/dev/null 2>&1 & elif command -v open >/dev/null; then open "\$URL"; fi
LAUNCH
chmod +x "$BIN/invoice-processor"
if [ -d "$HOME/.local/share/applications" ] || [ "$(uname)" = Linux ]; then
  mkdir -p "$HOME/.local/share/applications"
  printf '[Desktop Entry]\nType=Application\nName=Invoice Processor\nComment=Read invoices and review the extracted fields\nExec=%s\nTerminal=false\nCategories=Office;\n' "$BIN/invoice-processor" > "$HOME/.local/share/applications/invoice-processor.desktop"
fi

# 7 ---------------------------------------------------------------- self-test
step "Testing the installation"
if [ -z "${IP_SKIP_PIP:-}" ]; then
  (cd "$PREFIX/app/backend" && DATA_DIR="$DATA/data" "$PREFIX/venv/bin/python" - <<'PYEOF'
import cv2, numpy, starlette, uvicorn, pytesseract, pdf2image
from PIL import Image, ImageDraw, ImageFont
from app import ocr
img = Image.new("RGB", (460, 100), "white")
try: font = ImageFont.load_default(size=44)
except Exception: font = ImageFont.load_default()
ImageDraw.Draw(img).text((14, 20), "Invoice 12345", fill="black", font=font)
txt = pytesseract.image_to_string(img).strip()
assert "12345" in txt.replace(" ", ""), "OCR self-test read %r" % txt
PYEOF
  ) || fail "The self-test failed. Is Tesseract installed correctly?"
fi
bar 100 "Done"
printf '\n\nInstalled to %s\nStart it with:  invoice-processor      (also in your applications menu)\n' "$PREFIX"
case ":$PATH:" in *":$BIN:"*) ;; *) printf 'Note: add %s to your PATH to run it by name.\n' "$BIN";; esac
[ "$TRIAL_PAGES" != 0 ] && printf 'TRIAL build: documents over %s pages will be refused.\n' "$TRIAL_PAGES"
