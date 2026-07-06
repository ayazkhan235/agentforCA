# GST Agent — Virtual GST Executive for a CA Firm

Automates the monthly GSTR-1 preparation pipeline end-to-end, stopping exactly
where the law requires a human: the CA imports the prepared file into
**TaxPower GST**, which fetches GSTR-2B, reconciles, and files with DSC/EVC.

```
Client emails ─► Gmail fetch ─► match to client ─► save attachments
             ─► detect format (GSTR-1 JSON / Tally XML / Excel)
             ─► extract invoices ─► pre-validate (GSTIN, duplicates, negatives)
             ─► write TaxPower-importable Excel + portal JSON backup
             ─► email the CA: "ready — import into TaxPower"

CA (per client, ~3–5 min): TaxPower → Import Excel → review 2B reconciliation
                           → sign with DSC/EVC → file. Done.
```

**Design stance (Option A):** this system never touches the GST portal and never
fetches GSTR-2B — TaxPower does both with its own portal credentials. A dormant
GSTzen adapter (`gst_agent/gst/provider_gstzen.py`) exists for the API route
(Option B) if the firm ever wants early ITC-mismatch alerts; see that file's
header for the cost trade-off and activation steps.

The whole thing runs as a **local service on a Windows PC inside the firm's LAN**
(it must, to reach Tally on port 9000). Sensitive data stays on-premise. No
dashboard, no approval buttons — plain email notifications only.

> **For developers:** see [DEVELOPER.md](DEVELOPER.md) for a module-by-module,
> function-by-function map of the codebase.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env          # fill in Gmail/SMTP settings

python -m gst_agent.main ingest  --period 062026   # fetch mail, file attachments
python -m gst_agent.main process --period 062026   # extract → validate → Excel + notify
python -m gst_agent.main quarantine                 # list unmatched emails
python -m gst_agent.main quarantine --resolve <ID>  # mark one handled
python -m gst_agent.main watch --interval 15        # keep polling Gmail for client mail
#   watch only fetches mail FROM addresses in clients.csv / sender_map.csv
#   that has attachments and "GST" in the subject; it re-reads clients.csv
#   every cycle, so adding a new client there is picked up without a restart.
```

`run.bat` wraps both commands for Windows Task Scheduler (run on the 5th of
each month). Client roster lives in `clients.csv` (edited in Excel, synced to
the DB every run); unmatched sender addresses are mapped in `sender_map.csv`.

### clients.csv columns

| column | example | notes |
|---|---|---|
| code | `ABC` | short internal ID (folders, job IDs) |
| name | `ABC Pvt Ltd` | display name |
| gstin | `27ABCDE1234F1Z5` | |
| email | `a@abc.in;b@abc.in` | semicolon-separated |
| keywords | `abc,gst june` | optional subject-line match |
| tally_company | `ABC Pvt Ltd` | exact TallyPrime company name |
| file_password | `abc123` | optional — decrypts password-protected .xlsx automatically |

### Job lifecycle

```
RECEIVED → TALLY_EXPORTED → RECONCILED → DONE      (Excel written, CA notified)
                                       ↘ BLOCKED   (data errors — fix in Tally, auto-retries next run)
                          → FAILED                 (unexpected crash, error stored on job)
```

### Runtime layout

```
client_files/<CODE>/<MMYYYY>/
    gstr1.json / export.xml / Sales.xlsx   ← client's original attachment
    <CODE>_GSTR1_<MMYYYY>.xlsx             ← TaxPower import file (the deliverable)
    GSTR1_<MMYYYY>.json                    ← portal-format backup
    _unknown/                              ← unclassifiable / password-protected files
backups/<CODE>/<MMYYYY>.xml                ← rolling 3-month Tally backups
gst_agent.db                               ← SQLite: clients, jobs, quarantine
```

## Client onboarding email (send this to every client once)

Matching is far more accurate when clients use a fixed subject line. Send each
client this instruction (also see `SUGGESTED_SUBJECT_FORMAT` in
`gst_agent/ingestion/client_matcher.py`):

> **Subject to use every month:** `GST <Your Company Name> <Month Year>`
> Example: `GST ABC Pvt Ltd June 2026`
>
> Please email your monthly GST data (Tally export, JSON, or the Excel
> template we provided) to this address with the subject above. Attach the
> file for one month per email. Files sent with this subject are filed
> automatically; anything else may be delayed while we identify it manually.

Then put each client's company name (and common short forms) in the
`keywords` column of `clients.csv` — the subject rule matches at 0.90
confidence with zero AI cost, and the attachment lands in the right
`client_files/<CODE>/<MMYYYY>/` folder on the very first email from any new
sender address.

## Email → client matching (never guesses silently)

1. Deterministic signals first — learned sender, sender address, GSTIN in body,
   subject keyword.
2. Claude fallback for ambiguous mail, behind a confidence gate
   (leave `ANTHROPIC_API_KEY` blank to run without AI).
3. Anything below threshold is **quarantined** and the CA is emailed once with
   the exact `sender_map.csv` row to add. `python -m gst_agent.main quarantine`
   lists the queue; `--resolve <MESSAGE_ID>` marks an entry handled.

Password-protected .xlsx attachments: the client's pre-registered `file_password`
is tried first (decryption via msoffcrypto-tool); on success the decrypted file
is filed normally. If no password is registered or it fails, the file lands in
`_unknown/` and the CA is notified with the three ways to fix it (register the
password, ask for an unprotected resend, or unlock manually). Legacy `.xls`
files are not supported — the CA is asked to have the client re-save as `.xlsx`.

## Testing

```bash
pytest        # fully offline — mock mail / Tally / GSP
```

---

## Branch consolidation record

All development was consolidated into this branch on 2026-07-03. Old-branch
HEAD SHAs are kept so anything can be recovered from GitHub by commit ID:

| branch | HEAD | status |
|---|---|---|
| `claude/built-features-overview-ocp72k` | `68d803d` | **MERGED — DONE.** Became the trunk: multi-format ingestion, staging Tally import, rolling backup, CSV config, full test suite. |
| `claude/gsp-gstn-definitions-b7ltep` | `37d790b` | **PORTED — DONE.** Password-protected file handling + content-peek classifier moved into `filing_store.py` / `models.py` / `orchestrator.py`. Its `CLAUDE.md` (461-line phase roadmap) was NOT ported — it predates Option A and is superseded by this README. |
| `claude/file-changes-work-items-b0u5lt` (scaffold lineage) | `8453e4b` | **SUPERSEDED — DONE.** Option A refactor re-applied on the feature trunk; GSTzen adapter carried over to `gst/provider_gstzen.py`. |
| `claude/code-review-suggestions-0ypcnl` | `6f40df3` | **NOT MERGED — noted for future review.** Older lineage, superseded by the trunk pipeline. Worth mining later: richer `tally/exports.py` (company-existence check, sales+purchase collections, live ITC check), CLI ops commands (`approve/assign/quarantine/jobs`), `tests/test_email_gmail.py`, `tests/test_gsp_gstzen.py`, and an alternative GSTZen adapter with OTP flow + sandbox guard (`2e7e03a`). |
| `claude/intelligent-cori-it0cn5` | `882c30b` | **ANCESTOR — DONE.** The original scaffold; fully contained in this branch's history. |

## Remaining before first production run

1. Gmail OAuth: generate `token.json` once on the CA's machine
2. Fill `clients.csv` with real clients; seed `sender_map.csv`
3. Register `run.bat` in Windows Task Scheduler (5th of each month)
4. One manual `--period` run per client to verify end-to-end
5. Confirm TaxPower's Excel import accepts the generated column layout
   (`gst_agent/gst/taxpower_excel.py` — adjust headers there if TaxPower
   expects different names)

## Security posture

- Client-supplied Tally XML is validated (no DOCTYPE/ENTITY, must be
  well-formed) before it is embedded in any request to Tally.
- Attachment filenames are sanitised; client codes and periods are validated
  so nothing can write outside `client_files/`.
- Content-peek is capped at 30 MB (decompression-bomb guard).
- Secrets in `.env` are typed `SecretStr` — masked in logs and `repr()`.
- `file_password` values in `clients.csv` are necessarily plaintext — keep the
  project folder readable only by the CA's Windows account.
- All SQL is parameterised; the DB, files and backups never leave the machine.

## Guardrails

- This system never files — the CA signs and files inside TaxPower.
- Idempotent + resumable — re-running a period updates the same job.
- Tally XML imports go through a staging company first; the real company is
  backed up before any import touches it.
- The LLM never decides tax liability; the deterministic rules engine does.
