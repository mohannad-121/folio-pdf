# AM PDF Editor

**Every PDF tool. One place. Yours.**

AM PDF Editor is an open-source, self-hosted PDF workstation: view, edit, annotate, convert, merge, split, compress, OCR, sign, protect, redact and compare PDFs — all from a browser, on your own machine. Think Acrobat, without the subscription or the upload to someone else's cloud.

## Features

| Area | What you get |
| --- | --- |
| **View** | Fast pdf.js viewer, search, zoom, thumbnails, bookmarks/outline, text selection, read aloud, print |
| **Edit** | Edit existing text, add text/images/shapes, highlight, underline, strike, draw, sticky notes, links, watermarks, backgrounds, headers/footers, page numbers, crop, resize, metadata, bookmarks |
| **Organize** | Merge (PDFs, images, Office files), split, extract, delete, insert, reorder (drag & drop), rotate |
| **Convert from PDF** | Word (DOCX), Excel (XLSX), PowerPoint (PPTX), JPG/PNG/WebP/TIFF, HTML, text/Markdown, PDF/A |
| **Convert to PDF** | Word, Excel, PowerPoint, images, HTML/URL, text/Markdown, scans |
| **Optimize** | Compress (4 levels), OCR (Tesseract, 10+ languages), repair, flatten, grayscale |
| **Security** | AES-256 password protection, permissions, unlock, redaction (terms, regex, PII patterns, regions), sanitize hidden data |
| **Forms & Sign** | Fill forms, create fields, export/import data, draw/type/upload signatures, PKCS#12 digital signatures, signature verification |
| **Review** | Compare two PDFs (text + visual diff), accessibility audit, inspector, word count |
| **Viewer panels** | Threaded comments (replies, review status, checkmarks, groups, filters, unread state, XFDF import/export, summaries), callout / cloud / insert / replace / file / sound comment tools, layers, attachments, named destinations, page labels and links, and an Acrobat-style Measure tool (distance, perimeter, area, calibrated scale, snapping, CSV export) |
| **Forms designer & signing in the viewer** | *Prepare form* mode: drag text, multi-line, check box, radio, dropdown, list, date, signature, initials, button, image-button and barcode fields onto pages; move and resize with grid, guide and smart-guide snapping; multi-select with align / distribute / same size; duplicate across pages; click-to-set tab order; auto-detect fields as ghost proposals; properties for general, appearance, options, format, validation, calculation and button actions; FDF/XFDF/XML/CSV/JSON export and import. Filling honours AF number / percent / date / time / special formats and simple calculations, with Tab order, *Next required field* and *Clear form*. *Sign with certificate* (Digital ID or .p12, appearance, certify with DocMDP, timestamp, LTV), a Signatures panel (validity, timestamp, changes since signing, signed version, certificate details, trust signer) and a stamp library with dynamic and custom stamps |
| **Workspace services** | A Document Library with versions (*Save to library*; a document opened from the library saves as a new version, "Saved to Library vN"), share links with shared review, e-sign requests started from the open file, an AI Assistant side panel whose citations jump to the quoted text and whose actions replace the document in its tab, cloud storage (Google Drive, Dropbox, OneDrive, Box) for opening and saving, notifications, teams with SSO, and an installable app. Every tool page can take its input *From library* or *From cloud*, and every result can be saved to the library or the cloud, or shared |
| **Viewer reading & editing** | Document tabs, presentation mode, open from URL / library / cloud, personal bookmarks, rulers, grids and snapping guides, night and sepia modes, reflowed reading view, page labels, zoom menu; bold / italic text editing that keeps the document's font, whole-paragraph editing, a find-and-replace panel, in-place image crop / rotate / flip / brightness, paste images and text; customizable toolbar, editable keyboard shortcuts, print dialog |
| **Print production** | Page boxes (trim / bleed / art), Output Preview with separations and ink coverage, object inspector, ink manager, spot-to-process conversion, trap presets, preflight with fixups and custom profiles, hairline fixes, colour conversion, PDF/X, output intents, print preparation (marks, bleed), poster tiling, print with comments, Bates numbering |
| **Standards & accessibility** | PDF/A, PDF/X, PDF/UA and PDF/E checks (veraPDF when installed), auto-tagging, tag editor, reading order, alt text, table headers and spans, artifacts, accessibility properties and report |
| **Share & collaborate** | Share links with passwords, expiry, invitees and shared review comments; a *Shared with me* inbox; comment import / export / migration; PDF Portfolios |
| **E-sign** | Signature requests with signing order, roles, OTP / SMS verification, reminders, audit trail and a sealed completion certificate; reusable templates, bulk send and public signing web forms |
| **Library** | Personal document library with folders, tags, versions, trash, storage quotas, search across the library and embedded search indexes (catalog), and notifications |
| **Teams** | Organisations with members, roles, invitations, verified domains and SSO; shared policies (security policies, redaction code sets) |
| **Cloud connectors** | Google Drive, Dropbox, OneDrive / SharePoint and Box: browse, open, import and save back, with encrypted tokens |
| **Automate** | Action Wizard (multi-step actions, watched folders), JavaScript and document actions, structure / table / figure extraction, job webhooks with signed notifications, an embeddable viewer and a developers page with code samples |
| **AI** | AI Assistant with cited answers, summaries, writing help, AI translation, "ask AM PDF Editor to do it" tool runs, AI redaction finder, audio overviews, PDF to slides and PDF Spaces (multi-document Q&A). Works with Anthropic's API or a local Ollama model, or can be switched off |
| **Mobile capture** | Installable app (PWA) with camera scanning (edge detection, perspective fix, enhance), business-card capture, share-target and file-handler support, plus scan enhancement, OCR text correction and OCR quality reports |
| **Languages** | Interface in English, Arabic (right-to-left), Spanish, French, German and Portuguese |

### What is not included

AM PDF Editor covers the PDF work of Acrobat Pro, but some Adobe products are out of scope: native iOS /
Android apps (the installable web app covers phone capture), Adobe Express design tools, 3D PDF
(U3D / PRC) authoring, geospatial (GIS) PDF tools, scanner (TWAIN / WIA) drivers, Acrobat
Distiller, Microsoft Purview sensitivity labels, Office add-ins, AI image generation, and
knowledge-based authentication (KBA) identity checks for e-signatures.

## Download

Desktop apps for **Windows, macOS and Linux** are on the
[GitHub Releases page](https://github.com/mohannad-121/folio-pdf/releases/latest). They run
completely offline: the PDF engine is bundled and runs locally, nothing is uploaded anywhere.

| OS | File | Notes |
| --- | --- | --- |
| Windows 10/11 (x64) | `AM-PDF-Editor-<version>-win-x64-setup.exe` (installer) or `…-portable.exe` | The app is not code-signed yet, so SmartScreen shows "Windows protected your PC": click **More info → Run anyway**. Runs on Windows on ARM through x64 emulation. |
| macOS Apple silicon | `AM-PDF-Editor-<version>-mac-arm64.dmg` | Not signed/notarized yet. Open the DMG, drag AM PDF Editor to Applications, then **right-click the app → Open → Open** the first time. If macOS says the app "is damaged", run `xattr -dr com.apple.quarantine "/Applications/AM PDF Editor.app"`. |
| macOS Intel | `AM-PDF-Editor-<version>-mac-x64.dmg` | Same as above. |
| Linux (x64) | `.AppImage`, `.deb`, `.rpm` | AppImage: `chmod +x AM-PDF-Editor-*.AppImage && ./AM-PDF-Editor-*.AppImage` (needs `libfuse2` on Ubuntu 22.04+: `sudo apt install libfuse2`). Debian/Ubuntu: `sudo apt install ./AM-PDF-Editor-*.deb`. Fedora/openSUSE: `sudo dnf install ./AM-PDF-Editor-*.rpm`. |

The installed app updates itself from GitHub Releases (the portable Windows build does not).
A few tools need free system programs that are **not** bundled (they are large):
LibreOffice (Office ⇄ PDF), Tesseract (OCR) and Ghostscript (PDF/A). Open
**Help → Optional components** in the app to see what is detected and how to install each
one (`winget` / `brew` / `apt` one-liners), then restart the app.

## Quick start (Docker — recommended)

```bash
git clone https://github.com/mohannad-121/folio-pdf.git
cd folio-pdf
docker compose up --build
```

Open <http://localhost:8080>. The Docker image bundles LibreOffice, Tesseract, Ghostscript and every font you need.

## Development

**Backend** (Python 3.12+):

```bash
cd backend
python -m venv .venv && .venv\Scripts\activate   # or source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

API docs at <http://localhost:8000/docs>.

**Frontend** (Node 22+):

```bash
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>. Vite proxies `/api` to the backend.

Optional system tools for local dev (the Docker image includes them):

* [LibreOffice](https://www.libreoffice.org/) — Office ⇄ PDF conversion
* [Tesseract](https://github.com/tesseract-ocr/tesseract) — OCR
* [Ghostscript](https://www.ghostscript.com/) + [qpdf](https://qpdf.sourceforge.io/) — used by ocrmypdf and PDF/A

Set `FOLIO_SOFFICE_BIN` / `FOLIO_TESSERACT_BIN` in `backend/.env` if they are not on your PATH. `/api/health` reports what was detected.

### System programs and what degrades without them

AM PDF Editor runs without any of these programs. Each one turns on more tools. The Docker image includes Ghostscript, LibreOffice and Tesseract. In the desktop app, **Help → Optional components** shows which ones were found.

| Program | Used for | Without it |
| --- | --- | --- |
| [Ghostscript](https://www.ghostscript.com/) (`FOLIO_GS_BIN`) | PDF/A and PDF/X conversion, PostScript / EPS → PDF, separations preview, the desktop **AM PDF Editor printer**, and OCR through ocrmypdf | These tools return a clear error (HTTP 501) that says Ghostscript is needed. The printer shows a dialog with a download link. PDF/A *validation* still works with the built-in checker. |
| [LibreOffice](https://www.libreoffice.org/) (`FOLIO_SOFFICE_BIN`) | Word, Excel and PowerPoint → PDF; some PDF → Office paths | Office → PDF is turned off. PDF → Word, Excel and PowerPoint still work, because they use pure-Python converters. |
| [Tesseract](https://github.com/tesseract-ocr/tesseract) (`FOLIO_TESSERACT_BIN`) | OCR (searchable PDFs, scan to PDF, text from images) | The OCR tools are turned off. Scans are still made into PDFs, but you cannot search their text. |
| [veraPDF](https://verapdf.org/) (`FOLIO_VERAPDF_BIN`) | Validating PDF/A and PDF/UA against the reference rules | The built-in pikepdf checker validates on its own. When veraPDF is installed, its report is merged in and takes precedence for PDF/A and PDF/UA. |
| [jbig2enc](https://github.com/agl/jbig2enc) (`FOLIO_JBIG2_BIN`) | JBIG2 compression of black-and-white scans (PDF Optimizer) | Black-and-white images use CCITT Group 4 instead, and the optimizer report says so. Files come out a little larger. |
| qpdf | ocrmypdf and some repair steps | ocrmypdf needs qpdf, so OCR also stops working without it. |

## Configuration

Settings are environment variables (or lines in `backend/.env`). Every one is optional: with none
set, AM PDF Editor runs as a self-hosted single-user server with every tool unlocked, SQLite in
`FOLIO_DATA_DIR`, and the online services (email, AI, cloud storage) switched off.

**Core**

| Variable | Description |
| --- | --- |
| `FOLIO_DATA_DIR` | Where uploaded and generated files, keys and the SQLite database live (default `data`) |
| `FOLIO_DATABASE_URL` | SQLAlchemy URL; empty = SQLite in the data folder. Supabase `postgres://` URIs are accepted |
| `FOLIO_DATABASE_SSL_ROOT_CERT` | CA certificate for verified Postgres TLS |
| `FOLIO_MAX_UPLOAD_BYTES` | Largest accepted upload (default 500 MB) |
| `FOLIO_FILE_TTL_SECONDS` | Age after which working files are deleted (default 24 h) |
| `FOLIO_JOB_WORKERS` | Background job threads (default 4) |
| `FOLIO_CORS_ORIGINS` | Allowed browser origins (JSON list) |
| `FOLIO_STATIC_DIR` | Built frontend to serve (default `frontend/dist`) |
| `FOLIO_PUBLIC_URL` | Public URL of the frontend, used in emails, share and signing links |
| `FOLIO_PUBLIC_API_URL` | Public URL of the backend (OAuth redirect base); empty = taken from the request |
| `FOLIO_TRUST_PROXY` | Trust the first `X-Forwarded-For` hop (only behind your own reverse proxy) |
| `FOLIO_WEBHOOK_SECRET` | Default HMAC key for signing job webhook notifications |
| `FOLIO_SQLALCHEMY_PURE` | `1` forces the pure-Python database drivers |

**Accounts and billing**

| Variable | Description |
| --- | --- |
| `FOLIO_SUPABASE_URL`, `FOLIO_SUPABASE_PUBLISHABLE_KEY`, `FOLIO_SUPABASE_SECRET_KEY`, `FOLIO_SUPABASE_JWT_AUDIENCE` | Supabase Auth; accounts are on whenever the URL is set |
| `FOLIO_REQUIRE_MFA_FOR_SENSITIVE` | Require a second factor for billing, API keys and account deletion when the user has one |
| `FOLIO_BILLING_ENABLED` | Turn on plans and limits (off = open-source edition, everything unlocked) |
| `FOLIO_PADDLE_ENVIRONMENT`, `FOLIO_PADDLE_CLIENT_TOKEN`, `FOLIO_PADDLE_API_KEY`, `FOLIO_PADDLE_WEBHOOK_SECRET` | Paddle Billing credentials |
| `FOLIO_PADDLE_PRICE_{PLUS,PRO,MAX}_{MONTHLY,YEARLY}` | Paddle price ids per plan and interval |
| `FOLIO_TRIAL_DAYS` | Trial length shown on the pricing page |
| `FOLIO_ENTITLEMENT_SIGNING_KEY`, `FOLIO_ENTITLEMENT_TTL_DAYS` | Hosted server: Ed25519 private key that signs desktop-app plans, and how long a signed plan works offline (default 7 days). See [Plans in the desktop app](#plans-in-the-desktop-app) |
| `FOLIO_ENTITLEMENT_URL`, `FOLIO_ENTITLEMENT_PUBLIC_KEY`, `FOLIO_ENTITLEMENT_REFRESH_SECONDS`, `FOLIO_HOSTED_WEB_URL` | Desktop engine only (set by the Electron app): where to check the plan, the key that verifies it, how often to re-check (default 900 s) and the website for checkout |

**External programs** (empty = look on `PATH`)

| Variable | Description |
| --- | --- |
| `FOLIO_SOFFICE_BIN` | LibreOffice, for Office ⇄ PDF |
| `FOLIO_TESSERACT_BIN`, `FOLIO_OCR_LANGUAGES` | Tesseract OCR and its default languages (`eng`; join several with `+`, e.g. `eng+deu`) |
| `FOLIO_GS_BIN`, `FOLIO_GXPS_BIN` | Ghostscript (PDF/A, PDF/X, PostScript, separations) and GhostXPS (XPS to PDF) |
| `FOLIO_VERAPDF_BIN`, `FOLIO_VERAPDF_TIMEOUT` | veraPDF for PDF/A and PDF/UA validation |
| `FOLIO_FFMPEG_BIN` | ffmpeg, for media poster frames |
| `FOLIO_ICC_DIR`, `FOLIO_ICC_FOGRA39` | Folder of ICC profiles, and a FOGRA39 profile for CMYK output intents and colour conversion |

**Email and SMS**

| Variable | Description |
| --- | --- |
| `FOLIO_SMTP_HOST`, `FOLIO_SMTP_PORT`, `FOLIO_SMTP_USER`, `FOLIO_SMTP_PASSWORD` | SMTP server for invitations, share, e-sign and notification emails (no host = each email is saved as an `.eml` file in an outbox folder under the data folder) |
| `FOLIO_SMTP_SECURITY`, `FOLIO_SMTP_SENDER`, `FOLIO_SMTP_TIMEOUT` | `starttls`, `ssl` or `none`; the From address; the timeout in seconds |
| `FOLIO_NOTIFY_EMAIL`, `FOLIO_NOTIFY_MAX_PER_OWNER` | Also email in-app notifications; how many notifications each user keeps |
| `FOLIO_SMS_WEBHOOK_URL`, `FOLIO_SMS_WEBHOOK_SECRET` | Gateway that receives `{to, text}` for SMS one-time codes, optionally HMAC-signed |

**AI**

| Variable | Description |
| --- | --- |
| `ANTHROPIC_API_KEY` or `FOLIO_ANTHROPIC_API_KEY`, `FOLIO_ANTHROPIC_BASE_URL` | Anthropic API key (and an optional gateway URL) |
| `FOLIO_AI_PROVIDER` | `anthropic`, `ollama` or `off`; empty = Anthropic when a key is set |
| `FOLIO_AI_MODEL`, `FOLIO_AI_FAST_MODEL` | Models for answers and for quick tasks |
| `FOLIO_AI_FALLBACKS`, `FOLIO_AI_PDF_MODE`, `FOLIO_AI_CONTEXT_TOKENS`, `FOLIO_AI_MAX_OUTPUT_TOKENS`, `FOLIO_AI_TIMEOUT`, `FOLIO_AI_MAX_RETRIES` | Fallback behaviour, how PDFs are sent (`text` or native), context budget before page retrieval kicks in, output cap, timeout and retries |
| `FOLIO_AI_MONTHLY_TOKENS_{FREE,PLUS,PRO,MAX}` | Monthly token allowance per plan (`-1` = unlimited) |
| `FOLIO_OLLAMA_URL`, `FOLIO_OLLAMA_MODEL`, `FOLIO_OLLAMA_NUM_CTX` | Local Ollama server, model and context size |
| `FOLIO_TTS_URL`, `FOLIO_TTS_API_KEY`, `FOLIO_TTS_MODEL`, `FOLIO_TTS_VOICE_A`, `FOLIO_TTS_VOICE_B` | OpenAI-compatible text-to-speech endpoint for audio overviews (empty = browser speech) |

**Signatures and certificates**

| Variable | Description |
| --- | --- |
| `FOLIO_CERT_STORE_KEY` | Secret the Digital ID store encryption key is derived from (else a key file) |
| `FOLIO_TSA_URL` | Default RFC 3161 timestamp authority |
| `FOLIO_CERT_ALLOW_PRIVATE_URLS` | Allow TSA / OCSP / CRL requests, and LDAP certificate directory servers, on private network addresses |
| `FOLIO_SIGNATURE_FONT` | Font for signature appearances (default: bundled Noto) |
| `FOLIO_STAMPS_DIR`, `FOLIO_MAX_CUSTOM_STAMPS`, `FOLIO_MAX_STAMP_CATEGORIES` | Custom stamp storage and limits |

**Fonts**

The font library (the `/fonts` page) lists about 2,000 open-licence families (Google Fonts and Noto).
Each user downloads the families they need into *My fonts*. A downloaded family is cached once on the
server, offered in the editor, the FreeText comment tool and the watermark, page-number and
header & footer tools (as `gf-<id>`), and embedded in the PDF when it is saved.

| Variable | Description |
| --- | --- |
| `FOLIO_FONTS_DIR` | Shared font cache (default `<data dir>/fonts`) |
| `FOLIO_FONT_MAX_FILE_MB`, `FOLIO_FONT_CACHE_MAX_MB` | Largest single font file (default 40 MB) and total cache size (default 8 GB) |
| `FOLIO_FONT_DOWNLOAD_TIMEOUT`, `FOLIO_FONT_PACK_TIMEOUT` | Seconds for one family download (default 90) and for one popular-pack request (default 120) |
| `FOLIO_FONT_INSTALLS_PER_HOUR` | Downloads per user per hour (default 120; families already cached do not count) |
| `FOLIO_FONT_OFFLINE` | Never use the network; families already cached still work |
| `FOLIO_FONTMATCH_DIRS` | Extra folders of installed fonts used to match a document's fonts when editing text (separated by the OS path separator, `;` on Windows, `:` elsewhere) |
| `FOLIO_FONTMATCH_FC`, `FOLIO_FONTMATCH_SCAN` | Use fontconfig's `fc-match` when it is on `PATH`; scan the system font folders (both default true) |
| `FOLIO_FONTMATCH_NOTO_DIR` | Extra folder of Noto fonts offered as bundled fallbacks |

The installed-font index is cached in `<data dir>/fontmatch/index.json`. To regenerate the catalog
(`backend/app/data/font_catalog.json`), run `python backend/scripts/build_font_catalog.py`.

**E-sign** (`FOLIO_ESIGN_*`)

| Variable | Description |
| --- | --- |
| `FOLIO_ESIGN_SECRET` | HMAC key for recipient links (else a key file) |
| `FOLIO_ESIGN_SENDER_NAME`, `FOLIO_ESIGN_SENDER_EMAIL` | Sender shown, and who gets completion emails, when accounts are off |
| `FOLIO_ESIGN_CONSENT_TEXT` | Replaces the default electronic-records disclosure |
| `FOLIO_ESIGN_SEAL_ID`, `FOLIO_ESIGN_SEAL_PASSWORD` | Stored Digital ID used to seal completed agreements |
| `FOLIO_ESIGN_PLUS_MONTHLY_LIMIT`, `FOLIO_ESIGN_BULK_CAP_PRO`, `FOLIO_ESIGN_BULK_CAP_MAX` | Plan limits for requests and bulk sends |
| `FOLIO_ESIGN_SESSION_MINUTES`, `FOLIO_ESIGN_OTP_MINUTES`, `FOLIO_ESIGN_OTP_ATTEMPTS`, `FOLIO_ESIGN_OTP_RESEND_SECONDS`, `FOLIO_ESIGN_MAX_AUTH_FAILURES` | Signer session length and one-time-code rules |
| `FOLIO_ESIGN_MAX_PARTICIPANTS`, `FOLIO_ESIGN_MAX_FIELDS`, `FOLIO_ESIGN_MAX_DOCUMENT_MB`, `FOLIO_ESIGN_ATTACHMENT_MAX_MB`, `FOLIO_ESIGN_EMAIL_ATTACHMENT_MAX_MB` | Size limits per agreement |
| `FOLIO_ESIGN_SWEEP_SECONDS`, `FOLIO_ESIGN_LINK_DAYS_AFTER_END` | Reminder / expiry sweep interval, and how long signer links work after completion |

**Library, sharing and teams**

| Variable | Description |
| --- | --- |
| `FOLIO_LIBRARY_QUOTA_{FREE,PLUS,PRO,MAX}_MB` | Library storage per plan (defaults 50 / 500 / 500 / 500 MB, sized for Supabase's 1 GB free storage) |
| `FOLIO_LIBRARY_STORAGE` | Where library files live: `local` (disk), `supabase` (private Supabase Storage bucket; the disk is only a cache) or `auto` (default: `supabase` when `FOLIO_SUPABASE_URL` and `FOLIO_SUPABASE_SECRET_KEY` are set). Use cloud storage on hosts without a persistent disk |
| `FOLIO_LIBRARY_BUCKET` | Supabase Storage bucket for library files (default `am-library`, created private on first use) |
| `FOLIO_LIBRARY_TRASH_DAYS`, `FOLIO_LIBRARY_SWEEP_SECONDS`, `FOLIO_LIBRARY_MAX_FOLDER_DEPTH`, `FOLIO_LIBRARY_MAX_TAGS` | Trash retention, sweep interval and structure limits |
| `FOLIO_SHARE_SECRET` | HMAC key for share-link unlock sessions (else a key file) |
| `FOLIO_SHARE_SESSION_MINUTES`, `FOLIO_SHARE_PASSWORD_ATTEMPTS`, `FOLIO_SHARE_LOCKOUT_MINUTES` | Unlock session length and password lockout |
| `FOLIO_SHARE_RATE_*`, `FOLIO_SHARE_COMMENT_*`, `FOLIO_SHARE_UNLOCK_*` | Rate limits for public share links (burst and per-second) |
| `FOLIO_SHARE_MAX_INVITEES`, `FOLIO_SHARE_MAX_COMMENTS_PER_LINK`, `FOLIO_SHARE_REMIND_COOLDOWN_MINUTES`, `FOLIO_SHARE_COMMENT_NOTIFY_MINUTES` | Invite and comment limits, reminder and notification batching |
| `FOLIO_TEAMS_INVITE_TTL_DAYS`, `FOLIO_TEAMS_MAX_ORGS_PER_OWNER`, `FOLIO_TEAMS_MAX_MEMBERS`, `FOLIO_TEAMS_MAX_INVITES_PER_REQUEST`, `FOLIO_TEAMS_MAX_PENDING_INVITATIONS` | Team and invitation limits |
| `FOLIO_TEAMS_PUBLIC_RATE_PER_MINUTE`, `FOLIO_TEAMS_ACCEPT_RATE_PER_MINUTE`, `FOLIO_TEAMS_DNS_TIMEOUT` | Rate limits for invitation pages, and the DNS timeout for domain verification |
| `FOLIO_CATALOG_DIR`, `FOLIO_CATALOG_MAX_DOCS`, `FOLIO_CATALOG_MAX_ROWS` | Where library search indexes live and their size limits |

**Cloud connectors**

| Variable | Description |
| --- | --- |
| `FOLIO_GOOGLE_CLIENT_ID`, `FOLIO_GOOGLE_CLIENT_SECRET` | Google Drive OAuth app |
| `FOLIO_DROPBOX_APP_KEY`, `FOLIO_DROPBOX_APP_SECRET` | Dropbox app |
| `FOLIO_MS_CLIENT_ID`, `FOLIO_MS_CLIENT_SECRET`, `FOLIO_MS_TENANT` | Microsoft (OneDrive / SharePoint) app and tenant (default `common`) |
| `FOLIO_BOX_CLIENT_ID`, `FOLIO_BOX_CLIENT_SECRET` | Box app |
| `FOLIO_CONNECTOR_KEY` | Secret the token-encryption and OAuth state keys are derived from (else a key file) |
| `FOLIO_CONNECTOR_BIND_BROWSER`, `FOLIO_CONNECTOR_EXTERNAL_FLOW` | Require the same browser to finish OAuth; allow the system-browser flow the desktop app uses |
| `FOLIO_CONNECTOR_TIMEOUT`, `FOLIO_CONNECTOR_TRANSFER_TIMEOUT` | API and file-transfer timeouts (seconds) |

**Automation, capture and creation**

| Variable | Description |
| --- | --- |
| `FOLIO_WATCH_FOLDERS` | JSON list of watched folders for the Action Wizard; when set, the UI cannot change them |
| `FOLIO_WATCH_ROOTS`, `FOLIO_WATCH_ENABLED` | Base folders the UI may watch (required on hosted servers); start the folder poller |
| `FOLIO_ACTION_WORKERS`, `FOLIO_ACTION_STEP_TIMEOUT`, `FOLIO_ACTION_MAX_FILES` | Action run threads, per-step timeout and files per run |
| `FOLIO_CAPTURE_MAX_PAGES`, `FOLIO_CAPTURE_MAX_INPUT_PIXELS`, `FOLIO_CAPTURE_MAX_LONG_SIDE`, `FOLIO_CAPTURE_JPEG_QUALITY` | Camera scan limits and output quality |
| `FOLIO_TEMPLATES_DIR`, `FOLIO_MAX_TEMPLATE_BYTES`, `FOLIO_MAX_TEMPLATES` | Saved PDF templates |
| `FOLIO_WEB_CAPTURE_ALLOW_LOCAL` | Let Web Capture fetch private / intranet hosts |
| `FOLIO_WEB_CAPTURE_PAGE_BYTES`, `FOLIO_WEB_CAPTURE_ASSET_BYTES`, `FOLIO_WEB_CAPTURE_TOTAL_BYTES`, `FOLIO_WEB_CAPTURE_TIMEOUT`, `FOLIO_WEB_CAPTURE_BUDGET_SECONDS` | Web Capture size and time limits |

## Build the desktop app

The desktop app (`desktop/`) is an Electron shell. On start it launches the backend, frozen
with PyInstaller, on `127.0.0.1`. The backend also serves the built frontend, so the window loads
`http://127.0.0.1:<port>/` and everything is same-origin.

**Stable port.** The engine listens on the same port every time. It tries `FOLIO_DESKTOP_PORT`,
then `desktopPort` in `<userData>/config.json`, then **47821**. The backend is started with
`FOLIO_PUBLIC_URL=http://127.0.0.1:<port>`, so cloud-connector OAuth redirect URIs never change.
Register these redirect URIs with your OAuth apps:

```
http://127.0.0.1:47821/api/connectors/google/callback
http://127.0.0.1:47821/api/connectors/dropbox/callback
http://127.0.0.1:47821/api/connectors/onedrive/callback
http://127.0.0.1:47821/api/connectors/box/callback
```

If every candidate port is taken, the app falls back to a random port and logs a warning. Connectors then
need re-registering for that session. Set `FOLIO_DESKTOP_PORT` to a free port to avoid this.

### Plans in the desktop app

The desktop app uses the same AM PDF Editor account as the website.

* **Signed out:** the app has exactly the Free plan's tools and limits (daily tasks, file size,
  files per task), with lock icons on paid tools, the plan badge, **Upgrade** and **Pricing**.
* **Signed in** (same sign-in UI as the website): the local engine asks the hosted API for that
  account's plan and unlocks Plus, Pro or Max exactly like the website does, including trials and
  team seats. Your documents still stay on your computer; signing in does not move them anywhere.
* **Upgrading:** checkout and billing open the website (`/pricing?plan=…`, `/account`) in your
  browser, because Paddle cannot run on the app's local `127.0.0.1` page. When you come back to
  the app window it checks the plan again. **Account → Refresh plan** does the same on demand.
* **Offline:** the last successful check keeps working for 7 days. After that the app falls back
  to Free until it can reach the server again.

How it works: the hosted backend has `GET /api/auth/entitlement`. It takes the user's Supabase
access token and returns `{tier, plan_status, expires_at, token}`. `token` is a JWT signed with
Ed25519 (`EdDSA`) over the user id, the tier and the expiry. The desktop engine forwards the
signed-in user's own token to that endpoint at most every 15 minutes and verifies the answer with
the Ed25519 **public** key shipped in the app. It caches the result in
`<userData>/data/desktop-entitlement.json`. Editing that file cannot unlock anything: only tokens
signed by the server's private key count. The engine never gets the Supabase secret key or the
hosted database. The threat model is at the top of `backend/app/desktop_plan.py`.

**Set it up (once):**

1. Generate a key pair (run from `backend/`):

   ```bash
   .venv/Scripts/python -m app.desktop_plan      # or .venv/bin/python; prints both lines
   ```

   Or with nothing but `cryptography` installed:

   ```bash
   python -c "import base64;from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey as K;from cryptography.hazmat.primitives import serialization as s;k=K.generate();print('FOLIO_ENTITLEMENT_SIGNING_KEY='+base64.b64encode(k.private_bytes(s.Encoding.Raw,s.PrivateFormat.Raw,s.NoEncryption())).decode());print('FOLIO_ENTITLEMENT_PUBLIC_KEY='+base64.b64encode(k.public_key().public_bytes(s.Encoding.Raw,s.PublicFormat.Raw)).decode())"
   ```

2. **Render** (the hosted API): add the secret env var `FOLIO_ENTITLEMENT_SIGNING_KEY=<private key>`
   and redeploy. Optionally set `FOLIO_ENTITLEMENT_TTL_DAYS` (default `7`). Without the key the
   endpoint answers `503 entitlement_unavailable` and desktop users stay on Free.
3. **Desktop build:** fill `desktop/src/hosted-config.json`. Every value there is public:
   * `entitlementPublicKey`: the public key from step 1;
   * `supabaseUrl` and `supabasePublishableKey`: the same values as the website's
     `FOLIO_SUPABASE_URL` / `FOLIO_SUPABASE_PUBLISHABLE_KEY`. **Never** put the `sb_secret_…` key here;
   * `entitlementUrl` (hosted API) and `webUrl` (website) are already filled in.

   Environment variables with the same names as the backend settings (`FOLIO_ENTITLEMENT_URL`,
   `FOLIO_ENTITLEMENT_PUBLIC_KEY`, `FOLIO_HOSTED_WEB_URL`, `FOLIO_SUPABASE_URL`,
   `FOLIO_SUPABASE_PUBLISHABLE_KEY`) override the file at run time.
4. **Supabase:** nothing is required, because sign-in uses email codes and passwords. If you want
   links in sign-up emails to open the app, add `http://127.0.0.1:47821/**` to *Authentication →
   URL Configuration → Redirect URLs*.

If any of the four values is missing, or `FOLIO_ENTITLEMENT_URL=off`, the app starts exactly as
before: billing off, every tool unlocked, no accounts. That is what self-built and open-source
copies get. `docker compose`, `npm run dev` and the hosted deployment are unaffected, because they
never set `FOLIO_ENTITLEMENT_URL`.

**Library sync with your account.** In builds with plans, signing in also syncs the Document Library with
the account's cloud library, both ways and automatically (on sign-in, at start-up, on window focus, a few
seconds after a local change and every 5 minutes; with backoff while offline). New documents, new versions,
renames, moves, stars, tags, trash and restore travel in both directions. When the same document changed on
both sides, both are kept: the cloud copy keeps its name and the local one becomes
"<name> (conflict copy from this computer)". Documents that do not fit the plan's cloud storage stay on this
computer and are listed as "not synced (storage full)". The Library page shows the status and a **Sync now**
button. If the computer was synced with another account before, the app asks before uploading its documents
to the new account. Signing out stops syncing; local files stay. The engine does the work
(`backend/app/tools/library_sync.py`) with the signed-in user's own session, against the hosted API
(`GET /api/library/sync/manifest` and the regular library endpoints).

**Connect to an AM PDF Editor server and sync (self-built copies).** Builds without plans keep the manual
flow below; official builds hide it. Use **File → Connect to AM PDF Editor server…** and enter the server address and a
sign-in token, which is an API key from that server's Account → API keys. Only `http(s)` addresses are accepted.
The app checks them with `GET <server>/api/auth/me` and stores them in `<userData>/config.json`. The token is
encrypted with the system keychain (`safeStorage`) when one is available. **File → Sync library**, or an
automatic interval set in the same window, does the following:

* uploads local library documents the server does not have;
* pushes newer local copies as new versions;
* keeps both copies when the same document changed on both sides ("… (conflict from this computer, date)").

Changes made only on the server are left alone. **Disconnect** forgets the server; the local library stays
as it is. With no server configured, nothing changes. The web app can read the server's library through
`remote*` helpers in `frontend/src/lib/libraryClient.ts`. The token never leaves the main process.

**AM PDF Editor printer.** **File → Install AM PDF Editor printer…** adds a printer named "AM PDF Editor" that you can
print to from any app. Each printed document opens in a new viewer tab as a PDF.

* Windows: PowerShell `Add-PrinterPort` (a file in `<userData>\spool\`), the built-in *Microsoft PS
  Class Driver* and `Add-Printer`. Windows asks for administrator rights if they are needed.
* macOS / Linux: `lpadmin` with a `file:` device URI. CUPS needs `FileDevice Yes` in
  `cups-files.conf`; if that is missing, the app shows the exact commands.

The app watches the spool folder and converts each finished PostScript job with `POST /api/create/postscript`.
That endpoint **needs Ghostscript**; without it you get a dialog explaining what to install.
**Uninstall AM PDF Editor printer** removes the printer again.

Other desktop integrations:

* **Edit in external app.** Opens a page image in your image editor, and each save replaces the image in the PDF.
* **Native print bridge.** `desktopPrinters()` / `desktopPrint()` in `frontend/src/viewer/desktop.ts`.
* **Risky attachments.** Attachments with extensions that can run code (`.exe .js .vbs .bat .cmd .ps1 .html
  .hta .svg .lnk .scr .jar .msi` and similar) are never opened without a confirmation.

Unit tests for the port picker, the sync diff, the printer scripts and the plan settings: `npm test` in `desktop/`.

Requirements: Node 22+, the backend virtualenv from [Development](#development) (or any
Python 3.12+ with `backend/requirements.txt` installed; point `FOLIO_PYTHON` at it) plus
PyInstaller:

```bash
backend/.venv/Scripts/python -m pip install pyinstaller   # or backend/.venv/bin/python
cd desktop
npm install
npm run dev            # Electron + backend straight from backend/.venv (uses frontend/dist)
npm run dist           # build frontend + frozen backend, then installers for this OS -> desktop/dist/
```

* `npm run build:frontend` builds the SPA and copies it to `desktop/build/frontend-dist`.
* `npm run build:backend` runs `backend/folio.spec` with PyInstaller → `desktop/build/backend/`.
* `node scripts/smoke-backend.mjs` starts the frozen backend and checks health, `/`, upload and a tool call.
* `npm run dist:win` / `dist:mac` / `dist:linux` package for one OS. You can only build for the OS you
  are on, because the backend is a native binary. CI builds all of them.
* `FOLIO_DEV_URL=http://localhost:5173 npm run dev` points the window at a running Vite dev server
  instead (start the backend and `npm run dev` in `frontend/` yourself; Vite proxies `/api`).
* `npm run build:icons` regenerates `build/icon.png` / `icon.ico` (headless Edge/Chrome + Pillow).

Releases: pushing a tag `v*` runs [`.github/workflows/desktop.yml`](.github/workflows/desktop.yml),
which builds Windows (x64), macOS (arm64 + x64) and Linux (x64) and attaches the installers to a
**draft** release. Running the workflow manually uploads them as workflow artifacts instead.
Code signing and notarization switch on when the secrets `CSC_LINK`, `CSC_KEY_PASSWORD`, `APPLE_ID`,
`APPLE_APP_SPECIFIC_PASSWORD` and `APPLE_TEAM_ID` are added to the repository.

**Standards and conversion endpoints**

* `/api/certs/directories` manages LDAP certificate directories (list, create, delete). It also has
  `/{id}/search` and `/{id}/import`, which add recipients for certificate encryption.
* `/api/standards/pdfe` converts to PDF/E, and `/api/standards/declare` writes a conformance declaration.
* `/api/standards/pdfx` takes three options: `prefer_native`, `embed_fonts` and `bleed_mm`. PDF/X-4 is
  produced natively, so Ghostscript is not required.
* Office to PDF accepts `tagged`, `bookmarks`, `export_comments`, `pdfa` and `hidden_slides` (Impress).

## Developer platform

The `/developers` page is generated from the server you are on.

**Webhooks**

* **Job webhooks.** Add `callback_url` to the body of any job request. AM PDF Editor signs each delivery with
  `X-Folio-Signature: sha256=<hmac>`.
* **Account event webhooks.** Manage them under `/api/developer/webhooks` or on the Developers page. They
  cover the events `share.viewed`, `share.downloaded`, `share.commented`, `share.link.created`,
  `share.link.revoked`, `form.response.received`,
  `library.document.created`, `library.document.versioned`, `library.document.deleted`,
  `watch.run.completed` and `esign.*`.
* **Delivery.** Each subscription has its own secret, which is shown once and can be rotated. AM PDF Editor retries
  with backoff and uses the same SSRF protection as job webhooks. Repeated failures switch a subscription
  off (`FOLIO_WEBHOOKS_DISABLE_AFTER`, default 50). Retries wait on a timer, not in a worker, and each
  endpoint has at most `FOLIO_WEBHOOKS_PER_ENDPOINT_CONCURRENCY` (default 2) attempts in flight, with up to
  `FOLIO_WEBHOOKS_PER_ENDPOINT_QUEUE` (default 1000) waiting. A slow endpoint therefore never delays
  anyone else's events. `FOLIO_WEBHOOKS_WORKERS` sets the pool size (default 16).
* **Signatures.** Account events carry `X-Folio-Signature-V2: t=<unix>,v1=<hmac("<t>.<body>")>`, which also
  signs the timestamp, so verify this header to reject replays. `X-Folio-Signature` (body only) is still
  sent for older integrations. The SDK helpers accept either header.
* **Limits.** `FOLIO_WEBHOOKS_MAX_SUBSCRIPTIONS` (default 25) and `FOLIO_WEBHOOKS_TESTS_PER_MINUTE` (default 10).

**SDKs.** These live in `sdk/`:

* `sdk/node` (TypeScript) and `sdk/python`: hand-written helpers for upload, run a tool, wait for a job
  with backoff, download outputs and constant-time webhook verification.
* `scripts/gen-sdks.sh <server>`: generates full TypeScript, Python, Java and C# clients from
  `/openapi.json` with openapi-generator, through `npx` or Docker.

See [`sdk/README.md`](sdk/README.md).

**Integrations.** `GET /api/developer/openapi-v2` serves a Swagger 2.0 document with API-key security on the
`Authorization` header. It covers upload, convert, merge, OCR, compress, extract structure, generate
document, run a saved action and get a job.

* [`integrations/power-automate`](integrations/power-automate) has a Power Automate / Logic Apps custom
  connector (`apiDefinition.swagger.json` and `apiProperties.json`).
* [`integrations/uipath`](integrations/uipath) has UiPath HTTP Request templates.

**Embedding.** `/embed/<file_id>`, `/embed/share/<token>` and `/embed/library/<doc_id>` are bare viewer
pages for iframes. A share link keeps its password, download and print settings.

* **Query options:** `page`, `zoom`, `theme`, `toolbar`, `download`, `print`, `search`, `open`, `q`, `origin` and
  `annotations=1`. The last one turns on a comment tool whose notes are sent to the host page and never stored.
* **Events to the host:** `ready`, `open`, `page`, `pageview {page, ms}`, `selection`, `search`, `download`,
  `print`, `annotationsChanged` and `error`.
* **Commands from the host:** `goto`, `search`, `zoom` and `loadAnnotations`.

`public/embed.js` wraps all of this:

```html
<script src="https://YOUR-FOLIO/embed.js"></script>
<script>
  FolioEmbed.create('#viewer', { shareToken: 'TOKEN', annotations: true, onEvent: (e) => console.log(e) })
</script>
```

**PWA share target.** The installed web app accepts shared PDFs and photos. When no service worker is
active, `POST /share-target` stores the files with the same size limits as uploads and redirects. One PDF
goes to the viewer. Anything else goes to `/capture/received?ids=…`, where photos go to the scanner.

**Organization MFA.** When a team turns on *Require two-step verification*, its members must verify with
an authenticator app (aal2) before any sensitive action. The API answers `403 mfa_required` or
`403 mfa_enrollment_required`, and this applies even when `FOLIO_REQUIRE_MFA_FOR_SENSITIVE` is off. After
sign-in, the app asks for the code or walks the member through setting up an authenticator.

## Architecture

```
frontend/   React 19 + TypeScript + Vite + Tailwind, pdf.js viewer
backend/    FastAPI; PyMuPDF, pikepdf, pdf2docx, python-pptx, openpyxl,
            ocrmypdf, pyHanko, WeasyPrint, LibreOffice headless
desktop/    Electron shell; runs the PyInstaller-frozen backend as a local sidecar
```

* Upload once → get a `file_id` → chain any number of tools → download.
* Fast tools answer synchronously; slow ones (OCR, Office conversion) return a job you poll.
* The entry chunk carries only the shell, the home page and the tool and plugin catalogs. The viewer,
  tool pages, plugin pages and non-English dictionaries load on demand; React, motion, pdf.js and the
  icons are long-cached vendor chunks (`frontend/vite.config.ts`). Icons that catalogs name as strings
  (`icon: 'Combine'`) are collected at build time by the `virtual:tool-icons` plugin, so the whole
  lucide set never ships.
* Every tool is one Python module in `backend/app/tools/` with an `APIRouter`; routers are auto-discovered.
* Every tool page is one entry in `frontend/src/lib/tools.ts`; the UI is generated from it.
* Viewer side panels (comments, layers, attachments, destinations) call their feature routers
  directly. A change there saves a new version of the file; the open tab switches to it in place
  (`frontend/src/viewer/docSwap.ts`), so the view, panels and scroll position stay.

### Viewer deep links

`/view/<file_id>?page=N&highlight=<text>&library=<doc_id>` opens a document on page N (clamped to
the document), finds `highlight` on that page (or elsewhere if it moved) and flashes it. Acrobat's
open parameters work in the fragment too: `#page=3&zoom=150&search="word"&view=FitH&pagemode=thumbs`
(`pagemode` also takes `bookmarks`, `attachments`, `layers` and `none`; `zoom=Z,left,top` also
scrolls to that point of the page). The parameters are taken out of the address bar once applied,
and a link into a document that is already open in a tab is applied to that tab. With `library=<doc_id>` the tab
stays tied to that library document: *Save* also adds a new library version.

### Services in the shell

The header keeps All tools, Library, Sign requests and AI Assistant in the primary row and groups
the other sections under *More* (the mobile menu mirrors both). Service components are mounted from
their plugins (`frontend/src/pages/plugins/<module>/`) through lazy handles in
`frontend/src/components/services/`, each behind an error boundary, so a missing or failing service
leaves its control out instead of breaking the page. The viewer side lives in
`frontend/src/viewer/services.tsx` (dialogs, AI dock) and `serviceActions.ts` (library, e-sign).

## Tests

```bash
cd backend && pytest
cd frontend && npm run lint && npm run build
node --test desktop/src/__tests__/*.test.js
backend/.venv/Scripts/python -m pytest sdk/python/tests   # or backend/.venv/bin/python
```

## License

MIT
