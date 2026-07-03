"""End-to-end tests for the prep-and-notify pipeline.

New contract:
  ingest → RECEIVED, attachment saved
  process_job (clean data) → DONE + return JSON saved to folder + ready notification
  process_job (blocking error) → BLOCKED + blocked notification, nothing filed
  unmatched email → quarantined + unmatched notification sent (only once per email)
"""

import json
from decimal import Decimal
from pathlib import Path

from gst_agent.db import Database
from gst_agent.gst.provider import MockGstProvider
from gst_agent.ingestion.email_gmail import FetchedEmail, MockMailSource
from gst_agent.models import (
    Attachment,
    Client,
    EmailMessage,
    Invoice,
    JobStatus,
)
from gst_agent.notify import NullNotifier
from gst_agent.orchestrator import Orchestrator
from gst_agent.tally.exports import MockTallyExporter


def _clean_invoice(**kw) -> Invoice:
    base = dict(invoice_no="INV1", counterparty_gstin="27ABCDE1234F1Z5", hsn="9983",
                supply_type="b2b", taxable_value=Decimal("1000"), igst=Decimal("180"))
    base.update(kw)
    return Invoice(**base)


def _gstr1_json_bytes(invoices: list[Invoice]) -> bytes:
    """Serialise invoices to the flat 'invoices' GSTR-1 JSON format."""
    flat = [
        {
            "invoice_no": inv.invoice_no,
            "gstin": inv.counterparty_gstin,
            "taxable_value": float(inv.taxable_value),
            "igst": float(inv.igst),
            "cgst": float(inv.cgst),
            "sgst": float(inv.sgst),
            "supply_type": inv.supply_type or "b2b",
        }
        for inv in invoices
    ]
    return json.dumps({"invoices": flat}).encode()


def _make(tmp_path, emails, sales, gstr2b=None):
    db = Database(":memory:")
    db.upsert_client(
        Client(code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5",
               email_addresses=["accounts@abc.co.in"], tally_company="ABC Pvt Ltd")
    )
    notifier = NullNotifier()
    mail = MockMailSource(emails)
    tally = MockTallyExporter({"ABC Pvt Ltd": sales})
    # Option A: the orchestrator has no GSP dependency. A MockGstProvider is
    # still returned so tests can assert nothing was ever filed anywhere.
    gsp = MockGstProvider(gstr2b or {})
    orch = Orchestrator(db, str(tmp_path), mail, tally, notifier=notifier)
    return db, orch, gsp, notifier


def _email_from_abc(sales: list[Invoice] | None = None) -> FetchedEmail:
    """Build a FetchedEmail with a real GSTR-1 JSON attachment."""
    if sales is None:
        sales = [_clean_invoice()]
    content = _gstr1_json_bytes(sales)
    filename = "gstr1.json"
    msg = EmailMessage(
        message_id="m1", sender="accounts@abc.co.in", subject="June GST data",
        attachments=[Attachment(filename=filename, content_type="application/json",
                                size_bytes=len(content))],
    )
    return FetchedEmail(message=msg, contents={filename: content})


def test_happy_path_saves_file_and_notifies(tmp_path):
    inv = _clean_invoice()
    db, orch, gsp, notifier = _make(tmp_path, [_email_from_abc([inv])], [inv])

    jobs = orch.ingest("062026")
    assert len(jobs) == 1 and jobs[0].status is JobStatus.RECEIVED
    assert (tmp_path / "ABC" / "062026" / "gstr1.json").exists()

    job = orch.process_job("ABC:062026")
    assert job.status is JobStatus.DONE

    # Return file must be saved to the client folder.
    return_file = tmp_path / "ABC" / "062026" / "GSTR1_062026.json"
    assert return_file.exists(), "GSTR-1 JSON must be written to the client folder"

    # TaxPower import Excel must be written next to it (Option A deliverable).
    taxpower_file = tmp_path / "ABC" / "062026" / "ABC_GSTR1_062026.xlsx"
    assert taxpower_file.exists(), "TaxPower import Excel must be written"

    # Nothing was filed at the GSP — the CA does that manually.
    assert gsp.filed == {}

    # A "ready" notification must have been sent.
    assert len(notifier.sent) >= 1
    subject, body = notifier.sent[-1]
    assert "ready" in subject.lower()
    assert "GSTR1_062026.json" in body


def test_blocking_issue_sends_blocked_notification_and_does_not_file(tmp_path):
    bad = _clean_invoice(counterparty_gstin=None)   # MISSING_GSTIN → ERROR
    db, orch, gsp, notifier = _make(tmp_path, [_email_from_abc([bad])], [bad])
    orch.ingest("062026")

    job = orch.process_job("ABC:062026")
    assert job.status is JobStatus.BLOCKED
    assert job.blocking_issues
    assert gsp.filed == {}

    subject, body = notifier.sent[-1]
    assert "BLOCKED" in subject
    assert "Cannot file" in body


def test_unmatched_email_is_quarantined_and_notified(tmp_path):
    stranger = FetchedEmail(
        message=EmailMessage(
            message_id="m9", sender="stranger@nowhere.com",
            subject="June sales data attached",
            attachments=[Attachment(filename="Sales.xlsx", content_type="x", size_bytes=0)],
        ),
        contents={},
    )
    db, orch, _, notifier = _make(tmp_path, [stranger], [_clean_invoice()])
    jobs = orch.ingest("062026")

    assert jobs == []
    assert len(db.list_quarantine()) == 1

    assert len(notifier.sent) == 1
    subject, body = notifier.sent[0]
    assert "Unmatched" in subject
    assert "stranger@nowhere.com" in body
    assert "sender_map.csv" in body


def test_unmatched_email_notified_only_once_across_runs(tmp_path):
    """Re-running ingest for the same quarantined email must not re-notify."""
    stranger = FetchedEmail(
        message=EmailMessage(
            message_id="m9", sender="stranger@nowhere.com",
            subject="hello", attachments=[],
        ),
        contents={},
    )
    db, orch, _, notifier = _make(tmp_path, [stranger], [])
    orch.ingest("062026")
    orch.ingest("062026")   # same email appears again (simulates next scheduled run)
    assert len(notifier.sent) == 1


def test_protected_attachment_lands_in_unknown_and_notifies(tmp_path):
    """Ported from claude/gsp-gstn-definitions-b7ltep: password-protected file →
    _unknown/ + is_protected notification; job still created (RECEIVED)."""
    # CFBF magic header = encrypted Excel
    protected = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    msg = EmailMessage(
        message_id="m2", sender="accounts@abc.co.in", subject="June GST data",
        attachments=[Attachment(filename="data.xlsx",
                                content_type="application/vnd.ms-excel",
                                size_bytes=len(protected))],
    )
    fetched = FetchedEmail(message=msg, contents={"data.xlsx": protected})
    db, orch, _, notifier = _make(tmp_path, [fetched], [])

    jobs = orch.ingest("062026")
    assert len(jobs) == 1 and jobs[0].status is JobStatus.RECEIVED
    assert (tmp_path / "ABC" / "062026" / "_unknown" / "data.xlsx").exists()

    subjects = [s for s, _ in notifier.sent]
    assert any("protected" in s.lower() for s in subjects)
