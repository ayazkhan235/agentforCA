from pathlib import Path

from gst_agent.ingestion.filing_store import FilingStore, detect_kind
from gst_agent.models import Attachment
from gst_agent.tally.exports import build_gstr1_request, parse_invoices


def test_detect_kind():
    assert detect_kind("Sales_June.xlsx") == "sales"
    assert detect_kind("Purchase Register.xlsx") == "purchase"
    assert detect_kind("Bank Statement.pdf") == "bank"
    assert detect_kind("random.txt") == "unknown"


def test_save_attachment_routes_unknown_aside(tmp_path):
    store = FilingStore(tmp_path)
    att = Attachment(filename="mystery.bin", content_type="x", size_bytes=0)
    saved = store.save_attachment("ABC", "062026", att, b"data")
    assert saved.kind == "unknown"
    assert "_unknown" in saved.saved_path
    assert (tmp_path / "ABC" / "062026" / "_unknown" / "mystery.bin").exists()


def test_save_attachment_prevents_traversal(tmp_path):
    store = FilingStore(tmp_path)
    att = Attachment(filename="../../etc/passwd", content_type="x", size_bytes=0)
    saved = store.save_attachment("ABC", "062026", att, b"x")
    # Filename is sanitised and the file lands inside the client folder, not outside.
    client_dir = (tmp_path / "ABC" / "062026").resolve()
    written = Path(saved.saved_path).resolve()
    assert client_dir in written.parents
    assert not (tmp_path.parent / "etc" / "passwd").exists()


def test_build_gstr1_request_has_period_bounds():
    xml = build_gstr1_request("ABC Pvt Ltd", "062026")
    assert "1-Jun-2026" in xml and "30-Jun-2026" in xml
    assert "ABC Pvt Ltd" in xml


def test_parse_invoices_tolerates_missing_fields():
    xml = (
        "<ENVELOPE><VOUCHER><VOUCHERNUMBER>INV1</VOUCHERNUMBER>"
        "<PARTYGSTIN>27ABCDE1234F1Z5</PARTYGSTIN>"
        "<TAXABLEVALUE>1000.00</TAXABLEVALUE><IGSTAMOUNT>180</IGSTAMOUNT>"
        "</VOUCHER><VOUCHER><VOUCHERNUMBER>INV2</VOUCHERNUMBER></VOUCHER></ENVELOPE>"
    )
    invoices = parse_invoices(xml)
    assert len(invoices) == 2
    assert invoices[0].invoice_no == "INV1"
    assert str(invoices[0].taxable_value) == "1000.00"
    assert invoices[1].invoice_no == "INV2"  # missing fields default cleanly


def test_parse_invoices_bad_xml_returns_empty():
    assert parse_invoices("not xml") == []
