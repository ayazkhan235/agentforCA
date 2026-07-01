"""The per-client pipeline with a human-approval gate.

Flow (per client, per period)::

    ingest ─► RECEIVED ─► process ─► TALLY_EXPORTED ─► RECONCILED ─►
    AWAITING_APPROVAL  ── (CA clicks Approve) ──►  APPROVED ─► FILED

The pipeline **hard-stops** at ``AWAITING_APPROVAL``. Filing runs only via
``approve_and_file``, and only when there are no blocking (ERROR-severity) issues.
Every step is idempotent: re-running ``ingest`` / ``process_job`` for the same
client+period updates the same job rather than duplicating work.
"""

from __future__ import annotations

import logging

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
            self._db.quarantine_email(
                email.message_id, email.sender, email.subject,
                match.reason, email.model_dump_json(),
            )
            log.info("quarantined email %s (%s)", email.message_id, match.reason)
            return None

        client_code = match.client_code
        # Learn the sender for next month when the match was highly confident.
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

    # --- Phases 2-4: export, reconcile, review, stage -------------------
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

            draft = ReturnDraft(period=job.period, return_type="GSTR1",
                                invoices=sales, itc_mismatch=itc_diff)
            draft = self._gsp.stage_return(draft, client.gstin)
            job.draft = draft
            job.status = JobStatus.AWAITING_APPROVAL
            self._db.save_job(job)
        except Exception as exc:  # noqa: BLE001 - surface any adapter failure on the job
            return self._fail(job, f"{type(exc).__name__}: {exc}")

        self._send_summary(client, job)
        return job

    # --- Phase 5: approval gate -----------------------------------------
    def approve_and_file(self, job_id: str) -> Job:
        job = self._require_job(job_id)
        if job.status is not JobStatus.AWAITING_APPROVAL:
            raise RuntimeError(f"job {job_id} is not awaiting approval (is {job.status.value})")
        if job.blocking_issues:
            raise RuntimeError(
                f"job {job_id} has {len(job.blocking_issues)} blocking issue(s); "
                f"resolve them before filing"
            )
        client = self._db.get_client(job.client_code)
        if client is None or job.draft is None:
            return self._fail(job, "missing client or staged draft at approval")

        job.status = JobStatus.APPROVED
        self._db.save_job(job)
        arn = self._gsp.file_return(job.draft, client.gstin)
        job.draft = job.draft.model_copy(update={"gsp_reference": arn})
        job.status = JobStatus.FILED
        self._db.save_job(job)
        self._notify.send(
            f"GST filed: {client.name} {job.period}",
            f"Return filed for {client.name} (GSTIN {client.gstin}).\nARN: {arn}",
        )
        return job

    # --- helpers ---------------------------------------------------------
    def _send_summary(self, client, job: Job) -> None:
        if self._reviewer is not None:
            body = self._reviewer.summarise_issues(client, job.issues)
        else:
            body = "\n".join(f"[{i.severity.value}] {i.message}" for i in job.issues) \
                or "No exceptions found."
        status_line = "Waiting for CA review." if job.issues else "Ready to file."
        self._notify.send(
            f"GST review: {client.name} {job.period} — {len(job.issues)} issue(s)",
            f"{body}\n\nStatus: {status_line}",
        )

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
