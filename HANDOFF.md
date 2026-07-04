# GST Agent — Handoff Document
**Date:** 2026-07-03  
**Branch:** `claude/built-features-overview-ocp72k`  
**Repo:** `ayazkhan235/agentforCA`  
**Test status:** 73 / 73 passing

---

## What This System Does

A **Virtual GST Executive** for a CA firm. It runs monthly, fully automated:

1. Reads client emails via Gmail API
2. Matches emails to clients (by sender address, keywords, or AI)
3. Files attachments into per-client, per-period folders
4. Detects file format (GSTR-1 JSON / Tally XML / Excel template)
5. Extracts invoices, reconciles with GSTR-2B, runs validation rules
6. Saves a ready-to-file GSTR-1 JSON and emails the CA a plain notification
7. CA manually uploads the file to the GST portal and signs with DSC/EVC

**No dashboard. No approval buttons. No portal filing by the bot.** The CA retains full control of the final filing step.

---

## Key Design Decisions (Do Not Change Without Review)

| Decision | Reason |
|---|---|
| No web dashboard | Removed by user request — plain email notifications only |
| CSV-based client config | CA edits `clients.csv` in Excel; auto-synced on every run |
| No auto-filing at GSP | DSC/EVC signing must be done by the CA manually |
| Staging company for Tally XML | Validates data before touching CA's real Tally books |
| Rolling 3-month backup | Keeps storage bounded; pruned by calendar month |
| `quarantine_email()` returns bool | Prevents re-notifying CA for the same unmatched email on every run |
| File format priority: JSON > XML > Excel | Most authoritative source wins when folder has multiple files |
| `GSTR1_*.json` skipped by file detector | Avoids the output file being re-processed as input |

---

## Repository Structure

```
agentforCA/
├── clients.csv                  # CA edits this to add/update clients
├── sender_map.csv               # Maps unmatched sender email → client code
├── run.bat                      # Windows Task Scheduler entry point
├── client_template.xlsx         # (generate with scripts/generate_client_template.py)
├── scripts/
│   └── generate_client_template.py   # Produces the Excel template for clients
├── gst_agent/
│   ├── config.py                # All settings via .env (see .env.example)
│   ├── db.py                    # SQLite persistence (clients, jobs, quarantine)
│   ├── models.py                # Pydantic models: Invoice, Job, Client, etc.
│   ├── orchestrator.py          # Main pipeline: ingest → extract → reconcile → notify
│   ├── main.py                  # CLI: `ingest` and `process` subcommands
│   ├── ingestion/
│   │   ├── email_gmail.py       # Gmail API fetch + MockMailSource for tests
│   │   ├── client_matcher.py    # Matches email sender → client
│   │   ├── csv_loader.py        # Syncs clients.csv and sender_map.csv to DB
│   │   ├── file_detector.py     # Detects format; picks best file from folder
│   │   ├── gstr1_json_parser.py # Parses government GSTR-1 JSON
│   │   ├── excel_parser.py      # Parses standard CA Excel template
│   │   └── filing_store.py      # Saves attachments + writes GSTR1_MMYYYY.json
│   ├── tally/
│   │   ├── client.py            # HTTP-XML calls to TallyPrime (port 9000)
│   │   ├── exports.py           # export_gstr1, parse_invoices, MockTallyExporter
│   │   ├── backup.py            # BackupManager: save XML, prune old backups
│   │   └── importer.py          # TallyImporter: staging → validate → backup → real
│   ├── gst/
│   │   └── provider.py          # GSP interface + MockGstProvider
│   ├── review/
│   │   ├── rules.py             # Validation rules (MISSING_GSTIN, etc.)
│   │   └── report.py            # Builds ReviewIssue list from invoices
│   └── notify/
│       ├── email.py             # SMTP email notifier
│       └── whatsapp.py          # WhatsApp Cloud API notifier
└── tests/                       # 73 tests, all passing
```

---

## Job Lifecycle

```
RECEIVED → TALLY_EXPORTED → RECONCILED → DONE
                                       ↘ BLOCKED   (blocking validation errors)
                          → FAILED      (unexpected exception)
```

- **DONE**: File saved, CA notified "ready to file"
- **BLOCKED**: CA notified with specific errors to fix in Tally; will retry on next run
- **FAILED**: Unexpected crash; error message stored in `job.error`

---

## Multi-Format File Handling

When `process_job` runs, `pick_best_file(folder)` scans the client's period folder:

| Format | Detection | Parser |
|---|---|---|
| GSTR-1 JSON | `.json` extension + contains `b2b`/`fp`/`invoices` key | `gstr1_json_parser.py` |
| Tally XML | `.xml` extension | `tally/importer.py` (staging flow) |
| Excel template | `.xlsx` extension (legacy `.xls` unsupported → CA notified) | `excel_parser.py` |
| Unknown | Everything else | CA notified; skip |

Priority order: JSON > XML > Excel (highest-confidence source wins).

### Tally XML Safe Import Flow
1. Create `STAGING_<CLIENT_CODE>` company in Tally
2. Import client XML into staging
3. Export GSTR-1 from staging → validate (date range, duplicates, negative amounts)
4. **If validation fails** → delete staging, raise `ValidationError`, notify CA. Real company untouched.
5. **If validation passes** → backup real company XML → import into real company → delete staging

### 3-Month Rolling Backup
- Stored at `backups/<CLIENT_CODE>/<PERIOD>.xml`
- Manifest at `backups/manifest.json`
- Every `save()` call prunes entries where `calendar_month < 3 months ago`
- For 100 clients, ~12 MB total (Tally XML ~40 KB × 100 clients × 3 months)

---

## Client Configuration

### `clients.csv` columns
| Column | Example | Notes |
|---|---|---|
| code | `ABC` | Short internal ID, used in folder names and job IDs |
| name | `ABC Pvt Ltd` | Display name |
| gstin | `27ABCDE1234F1Z5` | Used for GSTR-2B fetch |
| email | `accounts@abc.co.in` | Semicolon-separate multiple addresses |
| keywords | `abc,gst june` | Optional subject-line keywords for matching |
| tally_company | `ABC Pvt Ltd` | Exact name in TallyPrime |

### `sender_map.csv` columns
| Column | Example |
|---|---|
| sender | `stranger@nowhere.com` |
| client_code | `ABC` |

**Workflow for unmatched emails:**
1. System quarantines the email and emails CA: "Unmatched email from X — add to sender_map.csv"
2. CA opens `sender_map.csv`, adds one row: `stranger@nowhere.com, ABC`
3. On next scheduled run, the mapping is loaded and the email routes correctly

---

## Configuration (`.env`)

```
GSP_PROVIDER=mock              # or taxpower / cleartax
ANTHROPIC_API_KEY=             # leave blank for offline / no AI review
GMAIL_CREDENTIALS_PATH=credentials.json
GMAIL_TOKEN_PATH=token.json
TALLY_URL=http://localhost:9000
NOTIFY_CHANNEL=email           # or whatsapp
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=ca@firm.com
SMTP_PASSWORD=
SMTP_FROM=ca@firm.com
NOTIFY_TO=ca@firm.com
DB_PATH=gst_agent.db
FILES_ROOT=client_files
GST_AGENT_BACKUP_ROOT=backups  # ← ADD THIS (missing from .env.example currently)
```

---

## Running the System

```bash
# Monthly run (Task Scheduler calls run.bat on Windows)
python -m gst_agent.main ingest              # fetch mail, file attachments
python -m gst_agent.main process             # extract → reconcile → notify

# Process a single client
python -m gst_agent.main process --client ABC

# Specific period
python -m gst_agent.main ingest --period 052026
python -m gst_agent.main process --period 052026

# Generate client Excel template
python scripts/generate_client_template.py   # writes client_template.xlsx
```

---

## What Was Built (This Session)

| Module | Status |
|---|---|
| `gst_agent/ingestion/file_detector.py` | Done |
| `gst_agent/ingestion/gstr1_json_parser.py` | Done |
| `gst_agent/ingestion/excel_parser.py` | Done |
| `gst_agent/ingestion/csv_loader.py` | Done |
| `gst_agent/tally/backup.py` | Done |
| `gst_agent/tally/importer.py` | Done |
| `gst_agent/tally/client.py` (extended) | Done |
| `gst_agent/orchestrator.py` (rewritten) | Done |
| `gst_agent/main.py` (updated) | Done |
| `gst_agent/config.py` (backup_root added) | Done |
| `scripts/generate_client_template.py` | Done |
| `clients.csv`, `sender_map.csv`, `run.bat` | Done |
| Dashboard removed entirely | Done |
| Tests: test_file_detector, test_excel_parser | Done |
| Tests: test_gstr1_json_parser, test_backup | Done |
| Tests: test_importer, test_orchestrator (updated) | Done |

---

## What Remains To Be Done

### High Priority (needed before first production run)

1. **Update `.env.example`**  
   Add `GST_AGENT_BACKUP_ROOT=backups` — currently missing from the example file.

2. **Gmail OAuth setup**  
   Run the one-time OAuth flow to generate `token.json` on the CA's machine:
   ```bash
   python -c "from gst_agent.ingestion.email_gmail import GmailMailSource; GmailMailSource('credentials.json','token.json').fetch()"
   ```

3. **GSP integration**  
   `gst/provider.py` has `MockGstProvider` and a stub. The real GSP (TaxPower / ClearTax) API credentials and HTTP calls need to be wired in. GSTR-2B fetch is currently mocked.

4. **Windows Task Scheduler setup**  
   Register `run.bat` to run on the 5th of each month (after the previous month's GST data is available). Guide the CA through this.

5. **First real client onboarding**  
   - Fill `clients.csv` with real client data
   - Map any known sender emails in `sender_map.csv`
   - Distribute `client_template.xlsx` to clients who don't use Tally
   - Run once manually with `--period` to verify end-to-end

### Medium Priority

6. **GSTR-1 JSON validation against government schema**  
   The output `GSTR1_MMYYYY.json` currently uses a flat format. It may need to be converted to the official API schema (`b2b`, `b2cs`, `exp` sections with `ctin`/`inv`/`itms` nesting) before the CA can upload it to the portal.

7. **AI review integration**  
   `AiReviewer` is wired but only activates when `ANTHROPIC_API_KEY` is set. Consider testing with a real key to tune the `classify_model` and `review_model` prompts.

8. **Multi-attachment handling**  
   If a client emails multiple files (e.g., sales + purchase ledger), only the highest-priority one is processed. The others sit in the folder unused. Consider logging which files were ignored.

9. **GSTR-9 annual return**  
   The 3-month rolling backup deletes older data. If GSTR-9 needs full-year data from Tally, a separate annual backup strategy is needed.

### Low Priority / Nice-to-Have

10. **WhatsApp notification testing**  
    `whatsapp.py` is implemented but untested with a real WhatsApp Business account.

11. **Email retry on SMTP failure**  
    `EmailNotifier` currently has no retry logic. If SMTP is flaky, notifications can be silently lost.

12. **`sender_map.csv` hot-reload**  
    Currently loaded only at startup. CA must restart for new mappings to take effect (or rely on the next scheduled run, which also reloads).

---

## Key File Locations at Runtime

```
client_files/
  ABC/
    062026/
      gstr1.json           ← original client attachment (input)
      GSTR1_062026.json    ← generated return file (CA uploads this)
  SHARMA_TEX/
    062026/
      export.xml
      GSTR1_062026.json

backups/
  manifest.json
  ABC/
    062026.xml             ← Tally backup before import
  SHARMA_TEX/
    062026.xml

gst_agent.db               ← SQLite: clients, jobs, quarantine
```
