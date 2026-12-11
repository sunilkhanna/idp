@echo off
rem Builds dist\InvoiceProcessor-Setup-<version>.exe  (needs Go 1.22+, Python 3, Node.js; internet on first run)
python build.py %*
