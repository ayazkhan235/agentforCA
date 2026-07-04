# Developer Guide — GST Agent

What every module, class, and function actually does, and how the pieces fit.
Read `README.md` first for the operational picture; this file is the code map.

**One paragraph version:** a monthly batch job (no server, no UI) reads client
emails from Gmail, figures out which client each email belongs to, saves the
attachments into per-client folders, extracts invoices from whatever format the
client sent (GSTR-1 JSON / Tally XML / Excel), runs deterministic validation
rules, writes a TaxPower-importable Excel, and emails the CA. The CA imports
that Excel into TaxPower GST, which does GSTR-2B reconciliation and portal
filing under the CA's DSC/EVC. This system never touches the GST portal.

---

## Data flow (what calls what)

```
main.py  ─► build_orchestrator()          wiring: settings → concrete adapters
         ─► Orchestrator.ingest(period)
               └─ MailSource.fetch()                       [email_gmail.py]
               └─ ClientMatcher.match(email)               [client_matcher.py]
                     ├─ matched   → FilingStore.save_attachment()  [filing_store.py]
                     │               └─ detect_kind / detect_kind_from_content
                     └─ unmatched → Database.quarantine_email() + notify CA once
         ─► Orchestrator.process_job(job_id)     for each client with a job
               └─ pick_best_file(folder)                   [file_detector.py]
               ├─ GSTR-1 JSON → parse_gstr1_json()         [gstr1_json_parser.py]
               ├─ Excel       → parse_excel_template()     [excel_parser.py]
               ├─ Tally XML   → TallyImporter.import_xml() [tally/importer.py]
               │                   staging co → validate → BackupManager.save()
               │                   → import into real co   [tally/backup.py]
               └─ report.build_report(invoices)            [review/report.py + rules.py]
               └─ FilingStore.save_return_file()      → GSTR1_<period>.json
               └─ TaxPowerExcelExporter.write_gstr1() → <CODE>_GSTR1_<period>.xlsx
               └─ status → DONE / BLOCKED → Notifier.send() [notify/]
```

Every external system sits behind a `Protocol` with a mock, so `pytest` runs
the whole pipeline offline.

---

## Module reference

### `config.py` — Settings
- **`Settings`** — pydantic-settings model; every `.env` var typed and validated
  once at startup. Secrets (`smtp_password`, `anthropic_api_key`,
  `whatsapp_token`, `gsp_api_key`, `gsp_client_secret`) are `SecretStr`, so
  `repr()`/logs mask them; call `.get_secret_value()` at the point of use.
- **`get_settings()`** — `lru_cache`d singleton accessor.

### `models.py` — Typed domain models (pydantic)
- **`JobStatus`** — job lifecycle enum: `RECEIVED → TALLY_EXPORTED → RECONCILED
  → DONE | BLOCKED | FAILED`.
- **`Client`** — one GST client: `code`, `name`, `gstin`, match signals
  (`email_addresses`, `subject_keywords`), `tally_company`, optional
  `file_password` for protected attachments.
- **`Attachment`** — filename/content-type/size + detected `kind`
  (sales/purchase/bank/instructions/notice/unknown) and `is_protected`.
- **`EmailMessage`** — a candidate GST-data email.
- **`ClientMatch`** — matcher output: `client_code | None`, `confidence`,
  `method` (sender/gstin/subject/ai/unmatched), `reason`. `.matched` property.
- **`Invoice`** — normalised invoice; `Decimal` money fields, `supply_type`
  (b2b/b2c/export/rcm), `direction` (sales/purchase).
- **`ReviewIssue`** — one rules-engine finding: `code`, `severity`, `message`.
- **`ReturnDraft`** — the prepared return. `itc_mismatch`/`gsp_reference` are
  Option-B-only fields; always defaults in Option A.
- **`Job`** — the orchestrator's unit of work, keyed `"{client_code}:{period}"`.
  `.blocking_issues` filters ERROR-severity issues.

### `db.py` — SQLite persistence
Thin wrapper storing pydantic models as JSON blobs (schema-stable). Single
connection; **not** concurrency-safe — the batch runs single-threaded.
- **`Database(path)`** — opens/creates; pass `":memory:"` in tests.
- Clients: **`upsert_client`**, **`get_client`**, **`list_clients`**.
- Jobs: **`save_job`** (upsert, refreshes `updated_at`), **`get_job`**,
  **`list_jobs(status=None)`**.
- Learned senders: **`remember_sender`**, **`lookup_sender`** (lowercased).
- Quarantine: **`quarantine_email`** (INSERT-or-ignore; returns True only for a
  *new* row — that bool is what stops repeat CA notifications),
  **`list_quarantine`**, **`resolve_quarantine`** (surfaced via the
  `quarantine` CLI subcommand in `main.py`).

### `orchestrator.py` — The pipeline
- **`Orchestrator(db, files_root, mail_source, tally_exporter, *,
  tally_importer, reviewer, notifier, match_threshold)`** — takes only
  interfaces; no GSP (Option A never touches the portal).
- **`ingest(period, query)`** — fetch mail → match → save attachments → create
  `RECEIVED` jobs. Unmatched mail is quarantined; the CA is notified once per
  message with the exact `sender_map.csv` row to add. Highly confident matches
  (≥0.95) are learned for next month. Password-protected attachments trigger a
  dedicated CA notification listing the fix options.
- **`process_job(job_id)`** — `_extract_invoices` → rules → write both output
  files → `DONE` (notify "ready") or `BLOCKED` (notify errors; next scheduled
  run retries) or `FAILED` (unexpected exception stored on `job.error`).
  Job state is saved *before* notifications are attempted.
- **`_extract_invoices(job, client)`** — `pick_best_file` on the client's
  folder, dispatches to the right parser. Tally XML goes through the safe
  importer when wired; falls back to direct XML parsing when not (offline).
- **`_notify_ready` / `_notify_blocked` / `_notify_unmatched`** — build the
  three CA email bodies (import instructions / blocking errors / sender_map
  fix line).
- **`_safe_notify(fn, ...)`** — wraps any notify call; a mail failure is logged,
  never re-raised, so a completed job can't be sunk by SMTP.
- **`_format_period("062026") → "June 2026"`** for human-readable emails.

### `ingestion/`

**`email_gmail.py`**
- **`FetchedEmail`** — an `EmailMessage` + `{filename: bytes}` contents.
- **`MailSource`** (Protocol) — `fetch(query) -> list[FetchedEmail]`.
- **`MockMailSource`** — canned list, for tests.
- **`GmailMailSource(credentials_path, token_path)`** — Gmail API, read-only
  scope; runs the OAuth flow on first use (writes `token.json`), then fetches
  messages matching `GMAIL_QUERY` and downloads attachment bytes. `fetch`
  walks **all** result pages via `nextPageToken` (a single page would silently
  drop mail past ~100 messages). Two same-named attachments within one email
  are suffixed (`name_2.ext`) so neither is lost.

**`client_matcher.py`**
- **`ClientMatcher(clients, *, threshold, learned_lookup, ai_classify).match(email)`**
  — the never-silently-guess resolver, in strict order: learned sender (1.0) →
  sender on client record (0.99) → client GSTIN found in subject/body (0.97) →
  subject keyword (0.90) → injected AI classifier (accepted only if confidence
  ≥ threshold) → unmatched (quarantine). The AI callable is injected so tests
  need no network.
- **`extract_gstins(text)`** — regex for the 15-char GSTIN format (also reused
  by the rules engine for validity checks).

**`csv_loader.py`**
- **`sync_clients(db, clients_csv)`** — upserts every `clients.csv` row into
  the DB (semicolon-split emails, comma-split keywords, optional
  `file_password`). Runs at the start of every CLI invocation. A malformed row
  (missing code/name/gstin) is skipped with an ERROR log naming the line
  number — one bad row never aborts the monthly run.
- **`sync_sender_map(db, sender_map_csv)`** — loads the CA's manual
  sender→client fixes; this is how quarantined senders get resolved.

**`filing_store.py`**
- **`detect_kind(filename)`** — regex patterns → sales/purchase/bank/
  instructions/notice/unknown.
- **`detect_kind_from_content(filename, content)`** — second chance
  when the filename says nothing: reads .xlsx first-row headers or first PDF
  page text and classifies. Expects plaintext bytes (decryption happens in
  `save_attachment` first); legacy .xls is skipped — openpyxl can't read it.
- **`is_excel_protected(content)`** — CFBF magic-header check. Only meaningful
  for .xlsx (a plain .xlsx is a zip archive); never call it for legacy .xls,
  which is CFBF even when unprotected.
- **`decrypt_excel(content, password)`** — decrypts a protected .xlsx via
  msoffcrypto-tool; returns plaintext bytes, or None on wrong password /
  missing library (never raises).
- **`_peek_excel` / `_peek_pdf`** — the actual content readers; every failure
  degrades to `"unknown"`, never raises.
- **`FilingStore(files_root)`**
  - **`folder_for(client_code, period)`** — `<root>/<CODE>/<MMYYYY>/`.
    Validates `client_code` (`[A-Za-z0-9_-]+`) and `period` (MMYYYY, month
    01–12) so a bad clients.csv value can never escape `files_root`.
  - **`save_attachment(..., file_password)`** — handle encrypted .xlsx up
    front (decrypt with `file_password` and file the PLAINTEXT bytes, or divert
    to `_unknown/` with `is_protected=True`), then classify (filename, then
    content-peek), write to the folder (`_unknown/` when unclassifiable),
    return the updated `Attachment`. The content-peek is skipped for files
    over `MAX_PEEK_BYTES` (30 MB) — decompression-bomb guard. Writes are
    collision-safe via `_dedupe`: identical bytes overwrite in place
    (idempotent re-runs), different bytes with the same name are written as
    `name_2.ext` instead of clobbering.
  - **`save_return_file(client_code, period, draft)`** — writes
    `GSTR1_<period>.json` (portal-format backup).
- **`_safe_name(name)`** — strips directories/odd characters from attachment
  names (path-traversal guard).

**`file_detector.py`**
- **`detect_format(path)`** — extension + content sniff → `FORMAT_GSTR1_JSON`
  (a `.json` with `b2b`/`fp`/`invoices` keys), `FORMAT_TALLY_XML`,
  `FORMAT_EXCEL`, or `FORMAT_UNKNOWN`.
- **`pick_best_file(folder)`** — scans the period folder, **skips the system's
  own outputs** (`GSTR1_*.json` and `*_GSTR1_*.xlsx` — critical for idempotent
  re-runs) and `_unknown/`, then returns the highest-priority candidate.
  Priority: JSON > XML > Excel (most-authoritative source wins).

**`gstr1_json_parser.py`**
- **`parse_gstr1_json(path)`** — handles both the official portal schema
  (`b2b`/`b2cs`/`exp` sections with `ctin → inv → itms` nesting; one Invoice
  per line item) and the flat `{"invoices": [...]}` export shape.

**`excel_parser.py`**
- **`parse_excel_template(path)`** — reads the standard client template
  (`scripts/generate_client_template.py` produces it), maps header names to
  fields, one Invoice per data row. Tolerant of column order. Native Excel
  date cells (openpyxl returns real `datetime` objects) are passed through
  directly — string-formatted dates go through `_parse_date`'s format list.

### `tally/`

**`client.py`** — transport only
- **`TallyClient(base_url, timeout=60)`** — POSTs XML envelopes to TallyPrime's
  HTTP gateway (port 9000); wraps network errors in **`TallyError`**.
- **`send(xml)`**, plus TDL envelope builders **`create_company`**,
  **`delete_company`**, **`import_vouchers`**, **`export_company_xml`** —
  the primitives the importer composes. Company names are XML-escaped, and
  `import_vouchers` runs **`_validate_voucher_xml`** on the client-supplied
  fragment first: DOCTYPE/ENTITY declarations are rejected and the fragment
  must be well-formed (checked under a wrapper root) — it cannot break out of
  the request envelope.

**`exports.py`** — request building + response parsing
- **`TallyExporter`** (Protocol) — `export_gstr1(company, period)`.
- **`build_gstr1_request(company, period)`** — TDL export envelope with
  DD-MMM-YYYY period bounds.
- **`parse_invoices(xml_text)`** — VOUCHER elements → `Invoice`s; tolerant of
  missing tags (defaults, never raises) so the *rules engine* decides what's
  actually wrong.
- **`HttpTallyExporter`** (real) / **`MockTallyExporter`** (canned, keyed by
  company name).

**`importer.py`** — the safety-critical piece
- **`TallyImporter(client, exporter, backup_manager).import_xml(client_code,
  tally_company, xml_data, period)`** — the staging flow:
  create `STAGING_<CODE>` → import there → export & validate → *only if clean*:
  back up the real company, import into it, delete staging. Any staging
  failure deletes staging and leaves the real company untouched.
- **`_validate(invoices, period)`** — dates inside the declared month,
  duplicate invoice numbers, negative amounts. Failures raise
  **`ValidationError`**, which `process_job` turns into a specific CA email.
- **`MockTallyImporter`** — canned; records what was "imported" for assertions.

**`backup.py`**
- **`BackupManager(backup_root).save(client_code, tally_company, period, xml)`**
  — writes `<root>/<CODE>/<period>.xml`, tracks it in `manifest.json`, and on
  every save prunes entries whose calendar month is older than 3 months.
- **`_cutoff_ym()`** — "3 calendar months ago" as a `YYYY-MM` string; string
  comparison does the chronology.

### `review/`

**`rules.py`** — the authoritative validator (the LLM never overrides it)
- **`check_invoices(invoices)`** — per-invoice checks: `DUPLICATE_INVOICE`(E),
  `MISSING_GSTIN`(E, B2B only), `INVALID_GSTIN`(E), `B2B_AS_B2C`(W),
  `MISSING_HSN`(W), `TAX_SPLIT_MISMATCH`(E — both IGST and CGST/SGST present).
  E = ERROR = blocks (job → BLOCKED); W = WARNING = reported but not blocking.
- **`check_itc(purchases, gstr2b, tolerance=₹1)`** — books-vs-2B total
  comparison. Option-B path; in Option A it receives empty lists and returns
  nothing (TaxPower owns 2B reconciliation).
- **`build_report(...)`** in **`report.py`** — runs both and returns
  `(issues, itc_diff)`.

**`ai_review.py`** — advisory LLM layer (optional; blank API key = fully off)
- **`AiReviewer(api_key, classify_model, review_model)`**
  - **`classify_client(email, clients)`** — asks Claude for
    `{"code", "confidence"}` JSON; *any* failure returns `(None, 0.0)` which
    means quarantine. The matcher still applies the confidence gate.
  - **`summarise_issues(client, issues)`** — turns rules findings into a short
    CA-readable summary; falls back to a plain bullet list on any failure. It
    summarises the given findings only — it cannot add or drop issues.

### `gst/`

- **`taxpower_excel.py` → `TaxPowerExcelExporter.write_gstr1(draft, code)`** —
  writes `<CODE>_GSTR1_<period>.xlsx` with columns Invoice No / Date / GSTIN /
  Party / Taxable Value / IGST / CGST / SGST / Rate / HSN / Supply Type.
  **This is the Option A deliverable** the CA imports into TaxPower. If
  TaxPower expects different header names, change them here only.
- **`provider.py`** — `GstProvider` Protocol (validate_gstin / fetch_gstr2b /
  stage_return / file_return) + `MockGstProvider` + `get_provider` factory.
  **Not wired into the pipeline** — retained for Option B and tests.
- **`provider_gstzen.py`** — DORMANT full GSTzen implementation (auth, 2B
  fetch, stage, file). Header comment explains when it's worth enabling and
  the per-call cost trade-off. Not imported anywhere at runtime.

### `notify/`

- **`__init__.py`** — `Notifier` Protocol (`send(subject, body)`) +
  `NullNotifier` (default no-op; also records `.sent` for tests).
- **`email.py` → `EmailNotifier`** — SMTP + STARTTLS, 30 s timeout, 3 attempts
  with 2 s/8 s backoff. Exhausted retries raise; the orchestrator's
  `_safe_notify` catches and logs.
- **`whatsapp.py` → `WhatsAppNotifier`** — Meta WhatsApp Cloud API text
  message per recipient. Failures are isolated per recipient (one bad number
  doesn't block the rest); raises only when every recipient fails.
  Implemented, untested against a real account.

### `main.py` — CLI + composition root
- **`_current_period()`** — previous calendar month as MMYYYY (the default when
  `--period` is omitted).
- **`_sync_csv(db)`** — syncs `clients.csv` + `sender_map.csv` on every run.
- **`build_orchestrator(db)`** — the ONLY place concrete adapters are chosen:
  Gmail, HTTP Tally exporter + safe importer + backup manager, optional
  `AiReviewer`, notifier by channel. Change wiring here, not in the pipeline.
- **`_build_notifier(s)`** — email if SMTP configured, WhatsApp if configured,
  else `NullNotifier`.
- **`main()`** — argparse: `ingest [--period]`, `process [--period] [--client]`.
  `--period` is validated (MMYYYY, month 01–12) before any work happens.

### `scripts/`
- **`generate_client_template.py`** — produces `client_template.xlsx`, the
  Excel the CA distributes to non-Tally clients (matches what
  `excel_parser.py` reads).
- **`seed_demo_client.py`** — inserts a demo client for local experiments.

---

## Extension points (where to plug things in)

| Want to… | Touch |
|---|---|
| Support Outlook instead of Gmail | implement `MailSource` in `ingestion/`, swap in `build_orchestrator` |
| Change TaxPower's expected columns | `gst/taxpower_excel.py` only |
| Add a validation rule | `review/rules.py` — return a `ReviewIssue`; ERROR blocks, WARNING reports |
| Support a new input file format | `file_detector.py` (detect + priority) + a parser + a branch in `Orchestrator._extract_invoices` |
| Enable the GSP API route (Option B) | `gst/provider_gstzen.py` header has the 4-step activation list |
| Different notification channel | implement `Notifier`, wire in `main._build_notifier` |

## Testing

`pytest` — 85 tests, fully offline. Map: `test_orchestrator` (end-to-end on
mocks incl. protected-file path), `test_client_matcher` (confidence gate),
`test_rules`/`test_review`, `test_file_detector` (incl. self-output skip),
`test_excel_parser` (incl. native date cells), `test_gstr1_json_parser`,
`test_importer` (staging safety), `test_backup` (3-month pruning),
`test_csv_loader`, `test_db`, `test_tally_and_store`,
`test_security_hardening` (XML injection guards, path validation,
collision-safe writes, CSV row skipping).

Conventions: mocks live next to their interfaces (`Mock*` classes), money is
`Decimal`, all module boundaries are `Protocol`s, and each module's docstring
states its contract — keep those up to date when changing behaviour.
