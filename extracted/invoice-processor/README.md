# Invoice Processor

Upload an invoice (PDF / image). The app OCRs it, **detects key → value pairs and tables**, draws them
on the page, and lets you **fix them with select / resize / box / lasso tools** and an editable grid. When you
press **Save & learn** it remembers that vendor's layout, so the next invoice from the same
vendor is extracted from what you taught it.

- **Frontend:** React 18 + Vite (SVG overlay editor, no UI libraries)
- **Backend:** Python, Starlette + Uvicorn, Tesseract (pytesseract), OpenCV, pdf2image/poppler
- **Storage:** plain JSON files under `DATA_DIR` (no database to run)

## Run it

### Docker (one command)
```bash
docker compose up --build        # http://localhost:8000
```

### Local dev
```bash
# system deps: tesseract-ocr, poppler-utils
cd backend && pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

cd frontend && npm install && npm run dev      # http://localhost:5173 (proxies /api to :8000)
```

## App layout

The sidebar is grouped by job:

| Section | Page | What it does |
|---|---|---|
| **Overview** | Dashboard | KPI tiles (documents, waiting, approved, confidence, failures, layouts), 14-day intake chart, review status, intake by source, live monitor status, recent documents and the activity feed. Refreshes every 5 s. |
| **Documents** | Process invoice | Upload + the box/lasso/table editor (unchanged). Shows the workflow check results for the open document. |
| | All documents | Every document with status / source filters, search, workflow check result, per-document CSV / JSON. |
| | Learned layouts · Handwritten forms | Unchanged. |
| **Configuration** | Email → Configuration | Add / connect / edit Gmail and Outlook accounts. |
| | Email → Monitor | Live mailbox status, queue counts, the email review list and **Review next**. |
| | Directory → Configuration | Folder, OCR engine, after-processing action, subfolders, duplicate handling. |
| | Directory → Monitor | Watch status, queue counts, the folder review list and **Review next**. |
| **Automation** | Workflow | The pipeline (Intake → OCR → Validate → Review → Approved → Export) with live counts, the rules, and the activity log. |
| | Generate | Build one export from many documents: Summary CSV (one row per invoice), Line items CSV, Fields CSV, or JSON, filtered by status, source, date range and name, with a live preview. |

## Workflow rules (`backend/app/workflow.py`)

Every new document, from upload, directory or email, is checked straight after it is read:

* **Validate**: required fields present (default `invoice_number, invoice_date, total`, using the canonical
  names from `extract.py`), at most *N* fields under the confidence threshold, and (optionally) a learned layout match.
* **Auto-approve** (off by default): if every check passes and the source is enabled (default: directory and email),
  the document is approved without review.
* **Export on approve** (off by default): each approved document, approved by a person or automatically, is written to
  an output folder as JSON, CSV or both (`EXPORT_DIR` env var sets the default folder).

Settings: `DATA_DIR/workflow.json`. Event log: `DATA_DIR/workflow_log.json` (last 300 events).

API: `GET /api/dashboard`, `GET|PUT /api/workflow`, `POST /api/workflow/revalidate`, `GET /api/workflow/evaluate/{id}`,
`GET /api/documents-summary`, `GET /api/generate?format=summary_csv|lines_csv|fields_csv|json&status=approved|needs_review|rejected|all&source=all|upload|watch|email&from=YYYY-MM-DD&to=YYYY-MM-DD&q=…` (add `preview=1` for a JSON preview).

## Review queue (reviewer productivity)

**Documents → Review queue** lists everything waiting for review, from every source, oldest first.

* **Exceptions first.** A document is an *exception* if it fails a workflow rule (checked live against the current
  rules), has fields the OCR was unsure of, or has nothing extracted. The reasons show as ⚑ chips. Everything else is *clean*.
* **Side-by-side review.** The selected document's page (with its boxes; unsure values dashed) sits next to its fields
  and, for the same vendor, the **last approved invoice**. Details that normally stay the same (bank account, tax ID,
  address, terms) are flagged when they differ, so a changed bank account stands out.
* **Bulk approve / reject.** Tick documents (or **Select N clean**) and approve or reject them in one go. Each one
  goes through the same events as a single approval, so workflow export and integrations (Zoho, S3, ...) still run.
* **Next exception.** Jumps straight to the next document that needs attention, in the queue and in the editor's review bar.
  In the editor, **⚑ Next unsure field** (key `E`) selects the next low-confidence or empty field, across pages.
* Keys in the queue: `J`/`K` next/previous · `A` approve · `X` reject · `E` next exception · `Space` select · `Enter` open in the editor.

API: `GET /api/review/queue?filter=all|exceptions|clean`, `GET /api/review/{doc_id}/compare`,
`POST /api/review/bulk {"ids": [...], "action": "approve"|"reject", "learn": false}`.

## Intake and storage connectors

Configuration → Integrations, grouped as Accounting, Messaging and Files & storage. A connector can **receive**
invoices (they go through OCR, the workflow rules and the review queue like any upload) and/or **send** approved ones.

| Connector | Receives | Sends | Needs |
|---|---|---|---|
| **WhatsApp** (Meta Cloud API) | photos and PDFs sent to your business number; optional reply to the sender | – | public HTTPS webhook URL (reverse proxy / Cloudflare Tunnel / ngrok) |
| **SFTP** | files in an inbox folder, then moved to *processed* (or kept / deleted) | JSON / CSV + original to an outbox folder | `pip install paramiko`; password or private key; optional host-key pinning |
| **Amazon S3** (and S3-compatible: MinIO, R2, Wasabi, Spaces) | objects under an inbox prefix | under an outbox prefix | `pip install boto3`; keys or the server's IAM role |
| **SharePoint / OneDrive** (Microsoft Graph) | files in a folder of a document library / OneDrive | uploads to a folder | Azure app registration (Web, client secret) |
| **Google Drive** | files in a Drive folder (Google Docs are skipped) | uploads to a folder | Google Cloud OAuth client (Web application), Drive API enabled |

Polling connectors are checked every 1–60 minutes (your choice) or with **Check for new files**. A file is taken only once it
has stopped changing for 15 s, is never read twice (by name/version *and* by content hash), and failed files are left where they
are. Install the optional packages with `pip install -r backend/requirements-integrations.txt` (Docker:
`--build-arg OCR_EXTRAS="paramiko boto3"`).

API (all connectors): `POST /api/integrations/{id}/poll`, `GET /api/integrations/{id}/intake` (arrivals),
`GET|POST /api/integrations/{id}/webhook` (webhook connectors).

## Architecture: how the code is split (and how to extend it)

```
backend/app/
  main.py              document routes + OCR pipeline; lists the feature MODULES below
  events.py            in-process event bus: document.processed / approved / rejected / reopened
  serialize.py         document → rows / dicts (shared by exports and integrations)
  workflow.py          rules + auto-approve + export-on-approve (subscribes to events)
  batch_api.py         watched-folder intake        email_api.py      Gmail / Outlook intake
  insights_api.py      dashboard, workflow API, generate     forms_api.py  handwritten forms
  integrations_api.py  generic HTTP API for every connector
  integrations/
    base.py            Integration contract, settings-field schema, HTTP helper
    registry.py        @register, instance(), public() (secrets never leave the server)
    store.py           settings + tokens, what was sent where, sync log
    mapping.py         document → normalized invoice (vendor, number, ISO dates, amounts, line items)
    sync.py            send now / background worker / "send on approve" (subscribes to events)
    storage.py         FileStoreConnector (list/read/move/write → intake + push) and OAuth2Mixin
    intake.py          intake worker: polls connectors, reads arrivals through the OCR pipeline
    zoho_books.py      Zoho Books        whatsapp.py   WhatsApp        sftp.py   SFTP
    s3.py              Amazon S3         msgraph.py    SharePoint / OneDrive     gdrive.py  Google Drive
  review_api.py        review queue: exceptions, side-by-side compare, bulk approve
frontend/src/
  pages.jsx            page registry: every sidebar entry and page in one list
  icons.jsx            icons          api.js   API clients (one object per feature)
  components/          one file per page / panel
```

* **New feature module (backend):** write `app/<feature>_api.py` with `routes` (and `lifespan(app)` if it runs
  background work), add it to `MODULES` in `main.py`. React to other features with `events.on(...)` rather than importing them.
* **New page (frontend):** add one entry to `PAGE_LIST` in `pages.jsx`; the sidebar, heading and routing follow.
* **New file store (Dropbox, Box, FTP...):** subclass `FileStoreConnector` and implement `list_inbox`, `read`, `finish`
  and `put`; intake, push, de-duplication and the settings form come for free.
* **New accounting connector (QuickBooks, Xero, Tally, ...):** one file `app/integrations/<name>.py` with a
  `@register`ed subclass of `Integration` that declares its `fields` and implements `push(doc, invoice)` (plus
  `authorize_url` / `finish_authorize` for OAuth, `options()` for dropdowns, `test()`); import it in
  `integrations/__init__.py`. The settings form, Connect button, send-on-approve, editor button, "Sent to" column and
  sync log all work with no frontend change.

## Zoho Books integration

Each approved invoice becomes a **vendor Bill** in Zoho Books (accounts payable), with the original PDF/image attached.

**Set up (once), in Configuration → Integrations → Zoho Books → Settings**

1. Pick your **Zoho data center** (India `zoho.in`, US `zoho.com`, EU, UK, Australia, Japan, Canada, Saudi Arabia, China).
2. In the Zoho API Console for that region (`https://api-console.zoho.<domain>`) add a **Server-based Application**.
   Its *Authorized Redirect URI* must be exactly the one shown in the app (e.g. `http://localhost:8000/api/integrations/oauth/callback`).
3. Paste the **Client ID** and **Client secret**, **Save settings**, then **Connect** and sign in. The organization is picked
   automatically if you have one; otherwise choose it, then choose the **expense account** for bill lines.
4. Optional: turn on **Send automatically when a document is approved**. Otherwise use **→ Send to Zoho Books** in the editor.

**What is sent**

| Invoice Processor | Zoho Books bill |
|---|---|
| Vendor field (or learned layout name) | `vendor_id`: found by name; created as a vendor if missing (or: find only / always one vendor) |
| Invoice number | `bill_number` (must contain a digit; label-like misreads are refused) |
| Invoice date / due date | `date` / `due_date` as YYYY-MM-DD (`03 Nov 2026`, `03/11/2026`, `O3 Dec 2O26` OCR slips handled; day-first or month-first setting) |
| PO number | `reference_number` |
| Line-item table (Description / Qty / Unit price / Amount) | `line_items`, each booked to the chosen expense account; without a table, one line for the subtotal/total |
| Tax | a separate "Tax" line, a Zoho tax applied to each line, or ignored |
| Rounding / discount difference | `adjustment`, so the bill total matches the invoice |
| Original file | bill attachment (up to 10 MB) |

Safe to retry: the app records what was sent (`integration_sent.json`), never sends a document twice unless you ask, and
before creating a bill checks Zoho for the same bill number and vendor. Tokens refresh automatically and are stored only
in `DATA_DIR/integrations.json` on the server (never sent to the browser), so protect that folder. Every attempt is in the
sync log on the Integrations page.

API: `GET /api/integrations`, `PUT /api/integrations/{id}`, `POST /api/integrations/{id}/connect|disconnect|test`,
`GET /api/integrations/{id}/options`, `POST /api/integrations/{id}/push/{doc_id}` (`{"force": true}` to resend),
`GET /api/integrations/{id}/preview/{doc_id}` (the normalized invoice, no network), `GET /api/integrations/{id}/log`,
`GET /api/documents/{doc_id}/integrations`.

## Using the editor

| Action | How |
|---|---|
| Select a box / its row | Click the box (blue = key, green = value, dashed = low confidence) |
| Move / resize | Drag the box / drag the orange handles (text is re-read from the words inside) |
| Pick text with a rectangle | **Box** tool (`R`) and drag |
| Pick text with a lasso | **Lasso** tool (`L`) and draw a loop around the words |
| Add a field | **+ Add field** (or just draw) → draw the key, then draw the value |
| Redraw one side | ⬚ button next to Key or Value in the side panel |
| Edit text | Type in the Key / Value inputs |
| Delete | `Delete` key or ✕ |
| Undo / redo | `Ctrl+Z` / `Ctrl+Shift+Z` |
| Add a table | **▦ Table** (`T`) → drag a rectangle (or lasso) around header + rows; columns are found automatically |
| Adjust columns | Select the table, drag the purple column dividers; drag the orange handles to resize the region |
| Edit table data | **Tables** tab: edit any cell/header, **+ Row**, delete a row/column (×), **↻ Re-detect columns** |
| Export a table | **CSV** button on the table (JSON export includes every table as a list of row objects) |
| Show raw OCR words | **OCR words** checkbox (helpful when lassoing) |

## How detection works (`backend/app/extract.py`)
1. Text comes from the PDF text layer when there is one (exact), otherwise from Tesseract
   (`--psm 11`, images upscaled to ≥1600 px, denoised).
2. Words are grouped into lines, lines into cells (wide gaps).
3. Pairs are found by, in order: `Key: Value`; `Key:` + block below (addresses); header row with
   values underneath; two-cell rows (`Subtotal ... $100`); known label alone with value below;
   vendor = largest text near the top. Table rows are deliberately *not* paired.
4. Each field gets a type (date / amount / id / email / text) and a confidence.

## Choosing an OCR engine
Tesseract is the default, but you can switch engine when it misreads a document:

| Engine | Install | Good for |
|---|---|---|
| **Tesseract** (default) | system package | clean printed invoices, PDFs |
| **Tesseract (fast)** | included | big batches of clean documents (~4× faster) |
| **RapidOCR** | `pip install rapidocr-onnxruntime` | printed documents; light CPU install |
| **EasyOCR** | `pip install easyocr` | phone photos, skewed / noisy scans |
| **PaddleOCR** | `pip install paddlepaddle paddleocr` | dense invoices, small print, other languages |
| **docTR** | `pip install python-doctr[torch]` | structured documents, clean word boxes |

* **On upload** pick an engine (your choice is remembered), or **Auto** to read page 1 with every installed engine
  and keep the one that finds the most words / key-value pairs.
* **After upload**, *OCR: … → Re-read* in the side panel re-reads the document with another engine, and
  *Compare installed engines* shows words found, key/values found, confidence, time and a preview for each so you can pick.
* Not-installed engines are listed (disabled) with their install command. Install into the backend's environment and restart.
* PDFs with an embedded text layer use that exact text by default; choosing an engine explicitly forces OCR instead.
* Neural engines return text *lines*; the app splits them into words so key/value detection, tables and lasso work the same.
* Config: `OCR_ENGINE` (default engine id), `OCR_LANGS_ISO` (e.g. `en,de` for EasyOCR/Paddle), `OCR_GPU=1`.
* Docker: `docker build --build-arg OCR_EXTRAS="rapidocr-onnxruntime" .`
* API: `GET /api/ocr/engines`, `POST /api/documents` (`engine` field), `POST /api/documents/{id}/reocr {engine}`,
  `POST /api/documents/{id}/compare {engines?, page?}`.

## Batch intake: watched folder + review inbox

Point the app at a folder (**Inbox → Settings**). Every PDF/image that lands in it is read automatically and
queued for a human to check.

1. **Drop files** into the folder (copy, scanner output, a network share, a mounted Docker volume, anything).
2. The watcher polls every few seconds. A file is only taken once its size and timestamp stop changing, so
   half-copied files are never read. Temp files (`~$x`, `.part`, `.crdownload`, hidden files) are ignored.
3. One worker reads files one at a time with the engine you chose (Default / Auto / a specific engine) and
   runs normal detection, including learned layouts and tables.
4. Results appear in **Inbox → Needs review** (nav badge shows the count). **Review next** opens the oldest one
   in the normal editor with a review bar:
   - **Approve & next** saves your corrections, teaches the app the layout, and opens the next file.
   - **Reject** marks it rejected (kept under *Rejected*). **Skip** leaves it for later.
5. **Approved CSV / JSON** in the inbox exports every approved document in one file.

After a file is read it is moved to `processed/` inside the watch folder (failures go to `failed/`), left in
place, or deleted (failures are never deleted). Identical files are not read twice unless you press *Read anyway*.
Failed files show the reason and can be retried. Pending files found at startup are picked up too.

Configure from the UI, or with env vars: `WATCH_DIR`, `WATCH_ENGINE`, `WATCH_AFTER` (`move|keep|delete`),
`WATCH_INTERVAL` (seconds). In Docker the folder must be mounted into the container (see `docker-compose.yml`,
which maps `./inbox` to `/inbox`). Settings and the job log are stored in `DATA_DIR` (`watch.json`, `watch_jobs.json`).

API: `GET /api/batch`, `PUT /api/batch/config`, `POST /api/batch/scan`, `POST /api/batch/jobs/{id}/retry`,
`DELETE /api/batch/jobs/{id}`, `POST /api/documents/{id}/review` (`approved|rejected|needs_review`),
`GET /api/batch/export?format=csv|json&status=approved`.

The API has no login. It lets a client choose which server folder is read, so run it on localhost or behind your own auth.

## When Tesseract misses table headers or values (`backend/app/recover.py`)

Tesseract assumes dark text on a light page. It typically returns *nothing* for white text on a dark or coloured
header bar, loses digits in small print, and gets thrown by skewed scans and ruling lines. A lost heading also stops
the table from being detected at all. The pipeline therefore adds second chances, cheapest first (all on by default;
`OCR_RECOVER=0` turns them off):

1. **Straighten scans.** Skew is estimated and removed (images and scanned PDFs; pages with a text layer are untouched).
2. **Header bars.** Wide filled bands are found, flipped to dark-on-light, upscaled and re-read. Their result replaces
   the garbage from the first pass. Ruling lines read as `|`, `_`, `[` are dropped.
3. **Small print.** If the median word is small the page is read again at 2x; a word is replaced only when the new
   reading is clearly more confident.
4. **Column structure.** Columns are taken from the body rows (a left-aligned heading over right-aligned numbers no
   longer creates a phantom column) and pale grid lines are found even next to a dark bar.
5. **Weak cells.** Cells that are empty or look wrong (a lone `%`, `2 20.00`) are cropped, upscaled and read as a single
   line, with a digits-only whitelist in numeric columns.
6. **No readable heading at all.** Three or more number-bearing lines in a row still become a table
   (`Column 1`, `Column 2`...), and the band above is read for a heading.
7. **Repair with what we know.** Heading words are snapped to the table vocabulary (`Qry` -> `Qty`, `Untt Price` ->
   `Unit Price`), and look-alike characters in patterned columns are fixed (`€-5005` -> `E-5005` when the column is
   `A-1001`-shaped). The original text is kept in the cell's `raw` field.
8. **Neural engine on just the hard parts.** Set `OCR_FALLBACK_ENGINE=rapidocr` (or `easyocr`, `paddleocr`, `doctr`, or
   `auto` for the first installed) and that engine re-reads only the cells Tesseract still could not read. Deep learning
   models are far better on stylised, faint or handwritten-looking text, and running them per cell keeps it fast.

In the editor, empty cells are outlined red and re-read cells are tinted amber (check those). Every table has a
**Re-read** control: pick *Enhanced Tesseract* or any installed engine and only that table is read again.
If nothing works, type the value: corrections are learned like any other edit.

Not included: table-structure networks (Table Transformer, PaddleOCR PP-Structure). They help with borderless tables
that have merged cells, but need PyTorch/Paddle (hundreds of MB) and a GPU to be pleasant. The engines above plug into
the same hooks if you want to add one.

## How table detection works (`backend/app/tables.py`)
1. A **header row** is a line of ≥3 cells containing column words (Description, Qty, Unit Price, Rate, Amount, HSN…).
   Rows below it are collected until a totals label (Subtotal/Tax/Total…), a `Label: value` line, a large gap or
   stray footer text. A header row of key/value labels (Invoice No | Date | Due Date) is *not* a table.
2. **Columns** come from ruled vertical lines in the image when the table is bordered, otherwise from the
   vertical white-space gaps between words (so right-aligned numbers work).
3. **Rows** come from text lines (fully ruled tables use the horizontal lines); wrapped lines that only
   continue a text column are merged into the row above.
4. Every cell keeps its box, each column gets a type (text / number / amount / date).
5. OCR strips ruling lines before reading (they otherwise hide whole tables from Tesseract) and merges two
   Tesseract passes (`OCR_PSM=11,6`) so lone digits such as a Qty of `2` are not lost.
6. *Save & learn* also remembers the table's columns and region for that layout. A later invoice of the same layout is
   rebuilt with those columns even when it has more or fewer rows.

## How learning works (`backend/app/learning.py`)
*Save & learn* stores, per vendor layout: where each value sits relative to its label, which
auto-detections you **rejected** (they are suppressed next time), and a fingerprint (header words +
labels). On upload the fingerprint is matched (≥ 0.5 similarity) and fields are re-placed from the
template — including fields the detector never finds on its own. Confirmed labels also feed a global
memory that makes the detector more willing to treat them as keys. Manage layouts under
**Learned layouts**; **↻** re-runs detection on an existing document with everything learned so far.

## API
`POST /api/documents` (multipart `file`) · `GET /api/documents` · `GET|PUT|DELETE /api/documents/{id}` ·
`GET /api/documents/{id}/export?format=json|csv[&table=ID]` · `POST /api/documents/{id}/table` (extract/re-extract a region) · `POST /api/documents/{id}/reextract` ·
`GET /api/templates` · `DELETE /api/templates/{id}`

## Tests
```bash
cd backend && python -m unittest discover -s tests -v     # extraction + learning, offline
cd frontend && npm test                                   # geometry / lasso maths
```

## Known limits / next steps
- Heuristics target typical invoice layouts; unusual designs need a correction + *Save & learn* once.
- Tables: merged/spanning header cells, nested tables and tables without any column gaps need a manual divider tweak.
- Templates are learned from page 1; multi-page invoices are detected per page but only page 1 is templated.
- A learned multi-line value (address) keeps its box height, so a longer address may be cut short.
- No auth / multi-tenancy yet: add a user id to `DATA_DIR` paths and an auth middleware to make it a real SaaS.
- Non-English: install the Tesseract language pack and set `OCR_LANG` (e.g. `eng+deu`).


## Installer
One-click installers live in `installer/` (Windows `.exe` with progress UI, `install.sh` for Linux/macOS). See `installer/README.md`.
