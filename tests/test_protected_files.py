"""Regression tests for password-protected .xlsx handling and legacy .xls policy.

Covers the fixes for:
  - decrypt_excel actually decrypting with the registered password (the old code
    passed a nonexistent ``password=`` kwarg to openpyxl, so unlock never worked)
  - protected files being handled up front in save_attachment, even when the
    filename alone would have classified them (they used to be filed encrypted
    and crash the parser later)
  - plain legacy .xls no longer being misreported as "password protected"
    (unencrypted .xls is CFBF too) and no longer being routed to openpyxl
  - the orchestrator marking a job FAILED before notifying on ValidationError,
    so a broken notifier can't leave the job in a stale state
"""

import io

import pytest

from gst_agent.db import Database
from gst_agent.ingestion.email_gmail import FetchedEmail, MockMailSource
from gst_agent.ingestion.file_detector import FORMAT_UNKNOWN, detect_format
from gst_agent.ingestion.filing_store import FilingStore, decrypt_excel, is_excel_protected
from gst_agent.models import Attachment, Client, EmailMessage, JobStatus
from gst_agent.orchestrator import Orchestrator
from gst_agent.tally.exports import MockTallyExporter
from gst_agent.tally.importer import ValidationError

PASSWORD = "pw123"


def _plain_xlsx(headers=("Invoice No", "Date", "Taxable Value")) -> bytes:
    from openpyxl import Workbook

    buf = io.BytesIO()
    wb = Workbook()
    wb.active.append(list(headers))
    wb.save(buf)
    return buf.getvalue()


def _encrypted_xlsx(password: str = PASSWORD) -> bytes:
    from msoffcrypto.format.ooxml import OOXMLFile

    enc = io.BytesIO()
    OOXMLFile(io.BytesIO(_plain_xlsx())).encrypt(password, enc)
    return enc.getvalue()


# --- decrypt_excel ---------------------------------------------------------

def test_decrypt_excel_roundtrip():
    from openpyxl import load_workbook

    encrypted = _encrypted_xlsx()
    assert is_excel_protected(encrypted)

    decrypted = decrypt_excel(encrypted, PASSWORD)
    assert decrypted is not None
    wb = load_workbook(io.BytesIO(decrypted))
    header = [c.value for c in next(wb.active.iter_rows(max_row=1))]
    assert header == ["Invoice No", "Date", "Taxable Value"]


def test_decrypt_excel_wrong_password_returns_none():
    assert decrypt_excel(_encrypted_xlsx(), "wrong") is None


def test_decrypt_excel_garbage_returns_none():
    assert decrypt_excel(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64, PASSWORD) is None


# --- save_attachment: protected .xlsx --------------------------------------

def _save(tmp_path, filename, content, file_password=None):
    store = FilingStore(tmp_path)
    att = Attachment(filename=filename, content_type="x", size_bytes=len(content))
    return store.save_attachment("ABC", "062026", att, content, file_password=file_password)


def test_registered_password_saves_decrypted_file(tmp_path):
    from openpyxl import load_workbook

    filed = _save(tmp_path, "Sales.xlsx", _encrypted_xlsx(), file_password=PASSWORD)
    assert filed.is_protected is False
    assert filed.kind == "sales"

    saved = tmp_path / "ABC" / "062026" / "Sales.xlsx"
    assert saved.exists()
    # The bytes on disk must be plaintext so the parser can read them later.
    assert not is_excel_protected(saved.read_bytes())
    load_workbook(str(saved))   # must not raise


def test_protected_with_wrong_password_lands_in_unknown(tmp_path):
    filed = _save(tmp_path, "Sales.xlsx", _encrypted_xlsx(), file_password="wrong")
    assert filed.is_protected is True
    assert filed.kind == "unknown"
    assert (tmp_path / "ABC" / "062026" / "_unknown" / "Sales.xlsx").exists()


def test_protected_without_password_diverted_even_with_named_file(tmp_path):
    """A protected file whose FILENAME classifies fine must still go to _unknown —
    filing it encrypted would just crash the parser downstream."""
    filed = _save(tmp_path, "Sales.xlsx", _encrypted_xlsx())
    assert filed.is_protected is True
    assert (tmp_path / "ABC" / "062026" / "_unknown" / "Sales.xlsx").exists()


# --- legacy .xls policy -----------------------------------------------------

def test_plain_xls_is_not_reported_as_protected(tmp_path):
    """Unencrypted legacy .xls is a CFBF file too — it must not trigger the
    password-protected alert."""
    fake_xls = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    filed = _save(tmp_path, "Sales.xls", fake_xls)
    assert filed.is_protected is False
    assert filed.kind == "sales"   # filename signal still applies


def test_xls_is_not_routed_to_the_excel_parser(tmp_path):
    """openpyxl cannot read .xls, so detect_format must not claim it as excel."""
    f = tmp_path / "Sales.xls"
    f.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    assert detect_format(f) == FORMAT_UNKNOWN


# --- orchestrator: ValidationError vs broken notifier ----------------------

class _RaisingNotifier:
    def send(self, subject: str, body: str) -> None:
        raise RuntimeError("SMTP down")


class _FailingImporter:
    def import_xml(self, client_code, tally_company, xml_data, period):
        raise ValidationError("invoice dates outside period")


def test_validation_error_marks_job_failed_even_if_notifier_raises(tmp_path):
    db = Database(":memory:")
    db.upsert_client(
        Client(code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5",
               email_addresses=["accounts@abc.co.in"], tally_company="ABC Pvt Ltd")
    )
    xml = b"<TALLYMESSAGE><VOUCHER/></TALLYMESSAGE>"
    msg = EmailMessage(
        message_id="m1", sender="accounts@abc.co.in", subject="June GST data",
        attachments=[Attachment(filename="sales.xml", content_type="text/xml",
                                size_bytes=len(xml))],
    )
    orch = Orchestrator(
        db, str(tmp_path),
        MockMailSource([FetchedEmail(message=msg, contents={"sales.xml": xml})]),
        MockTallyExporter(),
        tally_importer=_FailingImporter(),
        notifier=_RaisingNotifier(),
    )
    orch.ingest("062026")

    job = orch.process_job("ABC:062026")   # must not raise
    assert job.status is JobStatus.FAILED
    assert "outside period" in job.error
    assert db.get_job("ABC:062026").status is JobStatus.FAILED


def test_msoffcrypto_is_available():
    """requirements.txt lists msoffcrypto-tool; the decrypt path depends on it."""
    pytest.importorskip("msoffcrypto")
