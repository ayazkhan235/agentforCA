"""End-to-end dry-run of the pipeline on mocks — the plan's offline verification.

Covers: ingest → file → process → stage → AWAITING_APPROVAL hard stop → approve →
FILED, plus the guardrails (no auto-file, blocking issues block filing, unmatched
email is quarantined not guessed).
"""

from decimal import Decimal

import pytest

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


def _make(tmp_path, emails, sales, gstr2b=None):
    db = Database(":memory:")
    db.upsert_client(
        Client(code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5",
               email_addresses=["accounts@abc.co.in"], tally_company="ABC Pvt Ltd")
    )
    mail = MockMailSource(emails)
    tally = MockTallyExporter({"ABC Pvt Ltd": sales})
    gsp = MockGstProvider(gstr2b or {})
    orch = Orchestrator(db, str(tmp_path), mail, tally, gsp, notifier=NullNotifier())
    return db, orch, gsp


def _email_from_abc():
    msg = EmailMessage(
        message_id="m1", sender="accounts@abc.co.in", subject="June GST data",
        attachments=[Attachment(filename="Sales.xlsx", content_type="x", size_bytes=3)],
    )
    return FetchedEmail(message=msg, contents={"Sales.xlsx": b"xls"})


def test_happy_path_stops_for_approval_then_files(tmp_path):
    db, orch, gsp = _make(tmp_path, [_email_from_abc()], [_clean_invoice()])

    jobs = orch.ingest("062026")
    assert len(jobs) == 1 and jobs[0].status is JobStatus.RECEIVED
    # attachment was filed under the client folder
    assert (tmp_path / "ABC" / "062026" / "Sales.xlsx").exists()

    job = orch.process_job("ABC:062026")
    # Hard stop: pipeline must NOT auto-file.
    assert job.status is JobStatus.AWAITING_APPROVAL
    assert job.draft is not None and job.draft.gsp_reference.startswith("MOCK-STAGED")
    assert gsp.filed == {}, "nothing should be filed before approval"

    filed = orch.approve_and_file("ABC:062026")
    assert filed.status is JobStatus.FILED
    assert len(gsp.filed) == 1


def test_blocking_issue_prevents_filing(tmp_path):
    # B2B invoice with no GSTIN → MISSING_GSTIN (ERROR) → blocks filing.
    bad = _clean_invoice(counterparty_gstin=None)
    db, orch, gsp = _make(tmp_path, [_email_from_abc()], [bad])
    orch.ingest("062026")
    job = orch.process_job("ABC:062026")
    assert job.status is JobStatus.AWAITING_APPROVAL
    assert job.blocking_issues

    with pytest.raises(RuntimeError):
        orch.approve_and_file("ABC:062026")
    assert gsp.filed == {}


def test_unmatched_email_is_quarantined(tmp_path):
    stranger = FetchedEmail(
        message=EmailMessage(message_id="m9", sender="stranger@nowhere.com",
                             subject="hello", attachments=[]),
        contents={},
    )
    db, orch, _ = _make(tmp_path, [stranger], [_clean_invoice()])
    jobs = orch.ingest("062026")
    assert jobs == []
    assert len(db.list_quarantine()) == 1


def test_approve_requires_awaiting_state(tmp_path):
    db, orch, _ = _make(tmp_path, [_email_from_abc()], [_clean_invoice()])
    orch.ingest("062026")
    # Not processed yet → still RECEIVED → approve must refuse.
    with pytest.raises(RuntimeError):
        orch.approve_and_file("ABC:062026")
