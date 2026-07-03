"""The per-client pipeline: ingest → export → reconcile → save file → notify CA.

Flow (per client, per period)::

    ingest ─► RECEIVED ─► process_job ─► TALLY_EXPORTED ─► RECONCILED ─►
    DONE (file saved, CA notified)
    BLOCKED (blocking errors, CA notified to fix Tally data)

No approval gate — the CA receives a plain notification email and manually
uploads the ready-to-file JSON to the GST portal to sign and submit.
Every step is idempotent: re-running ingest / process_job for the same
client+period updates the same job rather than duplicating work.
"""

from __future__ import annotations

import calendar
import logging
from decimal import Decimal
from pathlib import Path

from .db import Database
from .gst.provider import GstProvider
from .ingestion.client_matcher import ClientMatcher
from .ingestion.email_gmail import FetchedEmail, MailSource
from .ingestion.filing_store import FilingStore
from .models import Attachment, Job, JobStatus, ReturnDraft
from .notify import Notifier, NullNotifier
from .review import report
from .review.ai_review import AiReviewer
from .tally.exports import TallyExporter

log = logging.getLogger("gst_agent.orchestrator")


def _format_period(period: str) -> str:
    """Convert MMYYYY to 'Month YYYY', e.g. '062026' → 'June 2026'."""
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
        gst_provider: GstProvider,
        *,
        reviewer: AiReviewer | None = None,
        notifier: Notifier | None = None,
        match_threshold: float = 0.80,
    ) -> None:
        self._db = db
        self._store = FilingStore(files_root)
        self._mail = mail_source
        self._tally = tally_exporter
        self._gsp = gst_provider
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

        job_id = f"{client_code}:{period}"
        job = self._db.get_job(job_id) or Job(
            id=job_id, client_code=client_code, period=period
        )
        folder = self._store.folder_for(client_code, period)
        job.folder = str(folder)

        saved: list[Attachment] = []
        for att in email.attachments:
            content = fetched.contents.get(att.filename)
            if content is None:
                continue
            saved.append(self._store.save_attachment(client_code, period, att, content))

        job.status = JobStatus.RECEIVED
        self._db.save_job(job)
        log.info("filed %d attachment(s) for %s", len(saved), job_id)
        return job

    # --- Phase 2: export, reconcile, save file, notify ------------------
    def process_job(self, job_id: str) -> Job:
        job = self._require_job(job_id)
        client = self._db.get_client(job.client_code)
        if client is None:
            return self._fail(job, f"unknown client {job.client_code}")

        try:
            company = client.tally_company or client.name
            sales = self._tally.export_gstr1(company, job.period)
            job.status = JobStatus.TALLY_EXPORTED
            self._db.save_job(job)

            gstr2b = self._gsp.fetch_gstr2b(client.gstin, job.period)
            issues, itc_diff = report.build_report(sales, purchases=[], gstr2b=gstr2b)
            job.issues = issues

            draft = ReturnDraft(
                period=job.period,
                return_type="GSTR1",
                invoices=sales,
                itc_mismatch=itc_diff,
            )
            return_path = self._store.save_return_file(job.client_code, job.period, draft)
            job.draft = draft
            job.status = JobStatus.RECONCILED
            self._db.save_job(job)

        except Exception as exc:  # noqa: BLE001
            return self._fail(job, f"{type(exc).__name__}: {exc}")

        if job.blocking_issues:
            job.status = JobStatus.BLOCKED
            self._db.save_job(job)
            self._notify_blocked(client, job)
        else:
            job.status = JobStatus.DONE
            self._db.save_job(job)
            self._notify_ready(client, job, return_path, sales)

        return job

    # --- Notification helpers -------------------------------------------
    def _notify_ready(self, client, job: Job, file_path: Path, sales: list) -> None:
        total_tax = sum((inv.igst + inv.cgst + inv.sgst for inv in sales), Decimal("0"))
        period_fmt = _format_period(job.period)
        warnings = [i for i in job.issues if i.severity.value == "warning"]
        warn_block = ""
        if warnings:
            lines = "\n".join(f"  ⚠ {w.message}" for w in warnings)
            warn_block = f"\n\nWarnings ({len(warnings)}):\n{lines}"
        body = (
            f"File saved to: {file_path}\n"
            f"Invoices: {len(sales)} | Total tax: ₹{int(total_tax):,}"
            f"{warn_block}\n\n"
            "Next step: Upload the file to the GST portal and file with DSC/EVC."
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
