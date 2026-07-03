"""Typed domain models shared across the pipeline.

Naming note: the review-finding type is ``ReviewIssue`` (not ``Exception``) to avoid
shadowing Python's built-in ``Exception``.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone
from decimal import Decimal

from pydantic import BaseModel, Field


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, enum.Enum):
    """Lifecycle of one client's monthly filing job. Ordered by pipeline stage."""

    RECEIVED = "received"            # email ingested, attachments filed
    TALLY_EXPORTED = "tally_exported"
    RECONCILED = "reconciled"        # GSTR-2B fetched + rules run
    DONE = "done"                    # file saved to folder, CA notified
    BLOCKED = "blocked"              # blocking errors found; CA notified, fix Tally data
    FAILED = "failed"                # unexpected exception in the pipeline


class Severity(str, enum.Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"       # blocks filing until resolved


class Client(BaseModel):
    """A GST client of the firm."""

    code: str                       # short internal code, e.g. "ABC"
    name: str
    gstin: str
    # Signals used to auto-match incoming email to this client.
    email_addresses: list[str] = Field(default_factory=list)
    subject_keywords: list[str] = Field(default_factory=list)
    tally_company: str | None = None  # company name as it appears in Tally
    file_password: str | None = None  # pre-registered password for protected files


class Attachment(BaseModel):
    filename: str
    content_type: str
    size_bytes: int
    saved_path: str | None = None
    # Best-guess document kind: sales | purchase | bank | instructions | notice | unknown
    kind: str = "unknown"
    is_protected: bool = False        # True if file is password protected


class EmailMessage(BaseModel):
    """A candidate GST-data email pulled from the mailbox."""

    message_id: str
    sender: str
    subject: str
    body: str = ""
    received_at: datetime = Field(default_factory=_utcnow)
    attachments: list[Attachment] = Field(default_factory=list)


class ClientMatch(BaseModel):
    """Result of resolving an email to a client."""

    client_code: str | None
    confidence: float               # 0..1
    method: str                     # sender | gstin | subject | ai | unmatched
    reason: str = ""

    @property
    def matched(self) -> bool:
        return self.client_code is not None


class Invoice(BaseModel):
    """A normalised sales/purchase invoice extracted from Tally."""

    invoice_no: str
    invoice_date: datetime | None = None
    counterparty_gstin: str | None = None
    counterparty_name: str | None = None
    taxable_value: Decimal = Decimal("0")
    igst: Decimal = Decimal("0")
    cgst: Decimal = Decimal("0")
    sgst: Decimal = Decimal("0")
    rate: Decimal | None = None      # combined GST rate %
    hsn: str | None = None
    supply_type: str = "b2b"         # b2b | b2c | export | rcm
    direction: str = "sales"         # sales | purchase


class ReviewIssue(BaseModel):
    """One finding from the rules engine / AI review."""

    code: str                        # e.g. "MISSING_GSTIN"
    severity: Severity
    message: str
    invoice_no: str | None = None
    amount: Decimal | None = None


class ReturnDraft(BaseModel):
    """A prepared GSTR-1/3B ready for the CA — NOT filed by this system.

    In Option A (TaxPower route) this is serialised to the TaxPower import
    Excel + a portal-format JSON backup. ``itc_mismatch`` and ``gsp_reference``
    are Option-B-only fields (GSP API route, see gst/provider_gstzen.py) and
    stay at their defaults in Option A.
    """

    period: str                      # "MMYYYY", e.g. "062026"
    return_type: str = "GSTR1"
    invoices: list[Invoice] = Field(default_factory=list)
    itc_mismatch: Decimal = Decimal("0")   # Option B only — 2B reconciliation is TaxPower's job
    gsp_reference: str | None = None       # Option B only — id returned when staged at a GSP


class Job(BaseModel):
    """One client's filing job for a period; the orchestrator's unit of work."""

    id: str
    client_code: str
    period: str
    status: JobStatus = JobStatus.RECEIVED
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)
    folder: str | None = None
    issues: list[ReviewIssue] = Field(default_factory=list)
    draft: ReturnDraft | None = None
    error: str | None = None

    @property
    def blocking_issues(self) -> list[ReviewIssue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]
