# Invoice Processor installer

## For users
**Windows 10/11 (64-bit):** double-click `InvoiceProcessor-Setup-1.0.0.exe`, accept the admin prompt, press **Install**. A progress window shows each step (Python, libraries, Tesseract OCR, Poppler, self-test). When finished, press **Launch**. Needs internet during install (about 300 MB of Python libraries) unless built with `--wheels`. Microsoft Edge or Chrome is used for the window.

Installed to `C:\Program Files\Invoice Processor`; your documents live in `C:\ProgramData\InvoiceProcessor\data` and are kept on update and (optionally) uninstall. Start Menu shortcuts: Invoice Processor, Stop, Uninstall. Re-running a newer installer updates in place and skips slow parts that haven't changed.

**Silent install** (IT / scripts): `Setup.exe /S [/D=C:\path] [--port=8000] [--no-desktop-shortcut] [--rapidocr] [--log]`. Log: `%TEMP%\InvoiceProcessor-Setup.log`.

**Linux / macOS:** `./installer/install.sh` (progress bar; uses apt/dnf/pacman/zypper/brew for Tesseract + Poppler). Run with `invoice-processor`. `--uninstall [--purge]` removes it.

**Unsigned warning:** the exe is not code-signed, so Windows SmartScreen may say "Unknown publisher" (More info -> Run anyway). Sign it with `signtool sign /fd SHA256 /tr <timestamp-url> /td SHA256 /a Setup.exe` to remove this.

## Trial builds (for a client to evaluate)
`python build.py --trial-pages 5` builds a separate installer, `InvoiceProcessor-Setup-<version>-Trial5pg.exe`, that works exactly like the full one but refuses any document over 5 pages with a clear "trial version" message (checked before OCR runs, so an oversized PDF fails fast). The setup window shows "TRIAL (max 5 pages/document)" in its title so nobody mistakes it for the full build. There's no time limit or feature lock beyond the page count — it's meant to be handed to a client to try on their own invoices. Build the normal, unlimited installer separately (`python build.py`, no flag) once they're ready to buy; both can be installed side by side since a trial build updates only another trial-tagged install (they share no install-dir name clash in practice, but don't ship both to the same machine).

## Source code is not shipped
The installer never embeds the Python source (`.py` files). `build.py` compiles `backend/app/*.py` to standalone `.pyc` bytecode (with a matching Python 3.12 interpreter — install `python3.12` or point `PY312=/path/to/python3.12` at one) and packs only the `.pyc` files plus `requirements.txt`; the installed app folder on the client's machine never contains your source. This is obfuscation, not real protection — a determined person can decompile `.pyc` back to near-original Python with tools like `decompyle3` — but it stops casual copying and keeps the source out of anything you hand to a client or reseller. The frontend is already shipped pre-built (minified JS/CSS from `frontend/dist`), not as React source.

## For developers
`python build.py` (or `build.bat`) downloads and caches Python 3.12 embeddable, Tesseract and Poppler (SHA-256 checked), compiles the backend to bytecode, builds the web UI, and cross-compiles the launcher and installer with Go to `dist/`. Flags: `--version X`, `--wheels` (bundle libraries for offline install), `--esbuild PATH`, `--sim` (Linux simulation build), `--trial-pages N` (trial build, see above). Tests: `cd go && go test ./...`; UI end-to-end against the simulation build: `tests/e2e_installer.py`.
