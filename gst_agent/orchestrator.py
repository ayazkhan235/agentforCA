"""The per-client pipeline: ingest → detect format → extract invoices → reconcile → notify.

Flow (per client, per period)::

    ingest ─► RECEIVED (attachment saved to folder)
           ─► process_job:
                detect file format
                ├─ GSTR-1 JSON  → read directly
                ├─ Tally XML    → staging validate → backup → import real company
                ├─ Excel        → parse standard template
                └─ unknown      → notify CA, skip
           ─► RECONCILED ─► DONE / BLOCKED
           ─► Notification email sent; CA imports the Excel into TaxPower,
              TaxPower fetches GSTR-2B + reconciles, CA signs (DSC/EVC) and files.

No approval gate here (Option A — TaxPower route). GSTR-2B is NOT fetched by this
system: TaxPower does that itself with its own portal credentials. The dormant
GSTzen adapter (gst/provider_gstzen.py) exists for the API route if ever needed.
Every step is idempotent: re-running for the same client+period updates the same job.
"""

from __future__ import annotations

import calendar
import logging
from decimal import Decimal
from pathlib import Path

from .db import Database
from .gst.taxpower_excel import TaxPowerExcelExporter
from .ingestion.client_matcher import ClientMatcher
from .ingestion.email_gmail import FetchedEmail, MailSource
from .ingestion.excel_parser import parse_excel_template
from .ingestion.file_detector import (
    FORMAT_EXCEL,
    FORMAT_GSTR1_JSON,
    FORMAT_TALLY_XML,
    pick_best_file,
)
from .ingestion.filing_store import FilingStore
from .ingestion.gstr1_json_parser import parse_gstr1_json
from .models import Attachment, Invoice, Job, JobStatus, ReturnDraft
from .notify import Notifier, NullNotifier
from .review import report
from .review.ai_review import AiReviewer
from .tally.exports import TallyExporter
from .tally.importer import ValidationError

log = logging.getLogger("gst_agent.orchestrator")


def _format_period(period: str) -> str:
    """Convert MMYYYY → 'Month YYYY', e.g. '062026' → 'June 2026'."""
    mm = int(period[:2])
    yyyy = period[2:]
    return f"{calendar.month_name[mm]} {yyyy}"


class Orchestrator:
    def __init__(
        self,
        db: Database,
        files_root: str,
        mail_source: MailSource,
        tally_exporter: TallyExporter,
        *,
        tally_importer=None,       # TallyImporter | MockTallyImporter | None
        reviewer: AiReviewer | None = None,
        notifier: Notifier | None = None,
        match_threshold: float = 0.80,
    ) -> None:
        # NOTE (Option A): this pipeline has NO GSP dependency — it never talks
        # to the GST portal. The GstProvider interface + gst/provider_gstzen.py
        # exist solely for the dormant Option B (API) route.
        self._db = db
        self._store = FilingStore(files_root)
        self._mail = mail_source
        self._tally = tally_exporter
        self._importer = tally_importer   # None = Tally XML not supported in this run
        self._reviewer = reviewer
        self._notify = notifier or NullNotifier()
        self._match_threshold = match_threshold

    # --- Phase 1: ingestion ---------------------------------------------
    def ingest(self, period: str, query: str | None = None) -> list[Job]:
        """Fetch mail, match to clients, file attachments; return created/updated jobs."""
        clients = self._db.list_clients()
        matcher = ClientMatcher(
            clients,
            threshold=self._match_threshold,
            learned_lookup=self._db.lookup_sender,
            ai_classify=self._reviewer.classify_client if self._reviewer else None,
        )
        jobs: list[Job] = []
        for fetched in self._mail.fetch(query):
            job = self._ingest_one(fetched, period, matcher)
            if job is not None:
                jobs.append(job)
        return jobs

    def _ingest_one(
        self, fetched: FetchedEmail, period: str, matcher: ClientMatcher
    ) -> Job | None:
        email = fetched.message
        match = matcher.match(email)

        if not match.matched:
            att_names = [a.filename for a in email.attachments]
            is_new = self._db.quarantine_email(
                email.message_id, email.sender, email.subject,
                match.reason, email.model_dump_json(),
            )
            if is_new:
                self._notify_unmatched(email, att_names, match.reason)
            log.info("quarantined email %s (%s)", email.message_id, match.reason)
            return None

        client_code = match.client_code
        if match.confidence >= 0.95:
            self._db.remember_sender(email.sender, client_code)

        client = self._db.get_client(client_code)
        file_password = client.file_password if client else None

        job_id = f"{client_code}:{period}"
        job = self._db.get_job(job_id) or Job(
            id=job_id, client_code=client_code, period=period
        )
        folder = self._store.folder_for(client_code, period)
        job.folder = str(folder)

        saved: list[Attachment] = []
        protected_files: list[str] = []

        for att in email.attachments:
            content = fetched.contents.get(att.filename)
            if content is None:
                continue
            filed = self._store.save_attachment(
                client_code, period, att, content, file_password=file_password
            )
            saved.append(filed)
            if filed.is_protected:
                protected_files.append(att.filename)

        # Protected files could not be classified — tell the CA what to do.
        if protected_files:
            self._safe_notify(
                self._notify.send,
                f"Password protected file(s) — {client_code} {period}",
                f"The following file(s) from {client_code} are password protected "
                f"and could not be opened:\n\n"
                + "\n".join(f"  • {f}" for f in protected_files)
                + "\n\nThey have been saved in the _unknown/ folder.\n"
                "Please do ONE of the following, then re-run:\n"
                "  1. Register the client's file password in clients.csv "
                "(file_password column) — future files decrypt automatically, OR\n"
                "  2. Ask the client to resend the file without a password, OR\n"
                "  3. Open the file yourself with the password, re-save it "
                "unprotected, and move it out of _unknown/ into the period folder.\n\n"
                "If a password IS registered but this still failed, the password "
                "is wrong or has changed — confirm it with the client.",
            )

        job.status = JobStatus.RECEIVED
        self._db.save_job(job)
        log.info("filed %d attachment(s) for %s (%d protected)",
                 len(saved), job_id, len(protected_files))
        return job

    # --- Phase 2: extract invoices, reconcile, save, notify --------------
    def process_job(self, job_id: str) -> Job:
        job = self._require_job(job_id)
        client = self._db.get_client(job.client_code)
        if client is None:
            return self._fail(job, f"unknown client {job.client_code}")

        try:
            sales, source_fmt = self._extract_invoices(job, client)
            if sales is None:
                # Notified inside _extract_invoices; mark failed.
                return self._fail(job, "no processable file found in client folder")

            log.info(
                "extracted %d invoice(s) from %s for %s (source: %s)",
                len(sales), job.client_code, job.period, source_fmt,
            )

            job.status = JobStatus.TALLY_EXPORTED
            self._db.save_job(job)

            # Option A (TaxPower route): GSTR-2B reconciliation happens inside
            # TaxPower — it fetches 2B with its own portal credentials when the
            # CA opens the return. Only structural pre-validation runs here
            # (MISSING_GSTIN, duplicates, negative amounts, date range).
            # For the API route (early ITC alerts), see gst/provider_gstzen.py.
            issues, itc_diff = report.build_report(sales, purchases=[], gstr2b=[])
            job.issues = issues

            draft = ReturnDraft(
                period=job.period,
                return_type="GSTR1",
                invoices=sales,
                itc_mismatch=itc_diff,
            )
            return_path = self._store.save_return_file(job.client_code, job.period, draft)
            # TaxPower-importable Excel next to the JSON; the CA imports this
            # into TaxPower, which then fetches GSTR-2B, reconciles, and files.
            taxpower_path = TaxPowerExcelExporter(return_path.parent).write_gstr1(
                draft, job.client_code
            )
            job.draft = draft
            job.status = JobStatus.RECONCILED
            self._db.save_job(job)

        except ValidationError as exc:
            # Staging validation failed — real Tally untouched. Mark the job
            # FAILED first so a flaky notifier can't leave it in a stale state.
            failed = self._fail(job, str(exc))
            self._safe_notify(
                self._notify.send,
                f"GSTR-1 IMPORT FAILED — {client.name}, {_format_period(job.period)}",
                f"Tally XML import failed validation:\n{exc}\n\n"
                "The client's data has NOT been imported into your Tally. "
                "Ask the client to re-export from a clean period.",
            )
            return failed

        except Exception as exc:  # noqa: BLE001
            return self._fail(job, f"{type(exc).__name__}: {exc}")

        # Persist the final status BEFORE notifying, and never let a flaky SMTP
        # crash the run after the work is done — log and continue instead.
        if job.blocking_issues:
            job.status = JobStatus.BLOCKED
            self._db.save_job(job)
            self._safe_notify(self._notify_blocked, client, job)
        else:
            job.status = JobStatus.DONE
            self._db.save_job(job)
            self._safe_notify(
                self._notify_ready, client, job, return_path, sales,
                taxpower_path=taxpower_path,
            )

        return job

    def _safe_notify(self, fn, *args, **kwargs) -> None:
        """Send a notification, downgrading any notifier failure to a log line."""
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - notification must never sink a completed job
            log.exception("notification failed (job state already saved)")

    # --- Invoice extraction (multi-format) --------------------------------
    def _extract_invoices(
        self, job: Job, client
    ) -> tuple[list[Invoice] | None, str]:
        """Detect the best file in the client folder and extract invoices from it.

        Returns (invoices, format_name) or (None, "") if nothing processable found.
        """
        folder = Path(job.folder) if job.folder else self._store.folder_for(
            job.client_code, job.period
        )

        if not folder.exists():
            self._notify.send(
                f"No files found — {client.name}, {_format_period(job.period)}",
                f"No attachment was found in: {folder}\n"
                "Check that the client's email was ingested correctly.",
            )
            return None, ""

        best = pick_best_file(folder)
        if best is None:
            self._notify.send(
                f"Unreadable file — {client.name}, {_format_period(job.period)}",
                f"A file was received but its format cannot be processed automatically.\n"
                f"Folder: {folder}\n\n"
                "Supported formats: GSTR-1 JSON, Tally XML, Excel (.xlsx only — "
                "for legacy .xls, ask the client to re-save as .xlsx).\n"
                "Please process this client manually.",
            )
            return None, ""

        path, fmt = best
        log.info("processing %s as %s", path.name, fmt)

        if fmt == FORMAT_GSTR1_JSON:
            return parse_gstr1_json(path), "GSTR-1 JSON"

        if fmt == FORMAT_EXCEL:
            return parse_excel_template(path), "Excel"

        if fmt == FORMAT_TALLY_XML:
            if self._importer is None:
                # Tally importer not wired (e.g., offline / mock run).
                log.warning("Tally XML received but importer not configured; parsing XML directly")
                from .tally.exports import parse_invoices
                return parse_invoices(path.read_text(encoding="utf-8")), "Tally XML (direct)"
            xml_data = path.read_text(encoding="utf-8")
            tally_company = client.tally_company or client.name
            invoices = self._importer.import_xml(
                job.client_code, tally_company, xml_data, job.period
            )
            return invoices, "Tally XML"

        return None, ""

    # --- Notification helpers -------------------------------------------
    def _notify_ready(
        self, client, job: Job, file_path: Path, sales: list,
        *, taxpower_path: Path | None = None,
    ) -> None:
        total_tax = sum((inv.igst + inv.cgst + inv.sgst for inv in sales), Decimal("0"))
        period_fmt = _format_period(job.period)
        warnings = [i for i in job.issues if i.severity.value == "warning"]
        warn_block = ""
        if warnings:
            lines = "\n".join(f"  ⚠ {w.message}" for w in warnings)
            warn_block = f"\n\nWarnings ({len(warnings)}):\n{lines}"
        taxpower_line = (
            f"TaxPower import file: {taxpower_path}\n" if taxpower_path else ""
        )
        body = (
            f"{taxpower_line}"
            f"Portal JSON (backup): {file_path}\n"
            f"Invoices: {len(sales)} | Total tax: ₹{int(total_tax):,}"
            f"{warn_block}\n\n"
            "Next step: Open TaxPower → Import the Excel file above → TaxPower "
            "fetches GSTR-2B and reconciles → review, sign with DSC/EVC, and file."
        )
        self._notify.send(
            f"GSTR-1 ready — {client.name}, {period_fmt}",
            body,
        )

    def _notify_blocked(self, client, job: Job) -> None:
        period_fmt = _format_period(job.period)
        lines = "\n".join(f"  ✗ {e.message}" for e in job.blocking_issues)
        body = (
            f"Cannot file — blocking errors found:\n{lines}\n\n"
            "Fix the data in Tally, then the system will re-process on the next "
            "scheduled run."
        )
        self._notify.send(
            f"GSTR-1 BLOCKED — {client.name}, {period_fmt} (action needed)",
            body,
        )

    def _notify_unmatched(self, email, attachment_names: list[str], reason: str) -> None:
        att_list = ", ".join(attachment_names) if attachment_names else "none"
        body = (
            "Could not identify the client for an incoming email:\n"
            f"  From: {email.sender}\n"
            f"  Subject: {email.subject}\n"
            f"  Attachment: {att_list}\n"
            f"  Reason: {reason}\n\n"
            "To fix: Open sender_map.csv and add this row:\n"
            f"  {email.sender}, <CLIENT_CODE>\n\n"
            "The system will pick it up on the next scheduled run."
        )
        self._notify.send(
            "Unmatched email — needs your attention",
            body,
        )

    # --- helpers ---------------------------------------------------------
    def _require_job(self, job_id: str) -> Job:
        job = self._db.get_job(job_id)
        if job is None:
            raise KeyError(f"no job {job_id}")
        return job

    def _fail(self, job: Job, message: str) -> Job:
        job.status = JobStatus.FAILED
        job.error = message
        self._db.save_job(job)
        log.error("job %s failed: %s", job.id, message)
        return job
