"""Tests for TallyImporter staging flow and validation."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gst_agent.models import Invoice
from gst_agent.tally.backup import BackupManager
from gst_agent.tally.importer import TallyImporter, ValidationError, _validate
from gst_agent.tally.exports import MockTallyExporter


def _inv(
    no: str = "INV-001",
    date_str: str = "2026-06-01",
    txval: float = 10000,
    igst: float = 1800,
) -> Invoice:
    from datetime import datetime
    return Invoice(
        invoice_no=no,
        invoice_date=datetime.fromisoformat(date_str),
        taxable_value=Decimal(str(txval)),
        igst=Decimal(str(igst)),
        cgst=Decimal("0"),
        sgst=Decimal("0"),
        supply_type="b2b",
    )


# ---------------------------------------------------------------------------
# MockTallyImporterClient
# ---------------------------------------------------------------------------

class MockTallyClient:
    """Tracks create/delete/import calls without touching Tally."""

    def __init__(self, export_xml: str = "<company/>") -> None:
        self._export_xml = export_xml
        self.created: list[str] = []
        self.deleted: list[str] = []
        self.imported: dict[str, str] = {}

    def create_company(self, name: str) -> None:
        self.created.append(name)

    def delete_company(self, name: str) -> None:
        self.deleted.append(name)

    def import_vouchers(self, company: str, xml_data: str) -> str:
        self.imported[company] = xml_data
        return "<ok/>"

    def export_company_xml(self, company: str, timeout=None) -> str:
        return self._export_xml


# ---------------------------------------------------------------------------
# _validate unit tests
# ---------------------------------------------------------------------------

def test_validate_passes_clean_data():
    invoices = [_inv("INV-001", "2026-06-01"), _inv("INV-002", "2026-06-15")]
    assert _validate(invoices, "062026") == []


def test_validate_empty_invoices():
    errors = _validate([], "062026")
    assert any("No invoices" in e for e in errors)


def test_validate_wrong_period():
    invoices = [_inv("INV-001", "2026-05-01")]  # May, not June
    errors = _validate(invoices, "062026")
    assert any("outside" in e for e in errors)


def test_validate_duplicate_invoice_numbers():
    invoices = [_inv("INV-001"), _inv("INV-001")]
    errors = _validate(invoices, "062026")
    assert any("Duplicate" in e for e in errors)


def test_validate_negative_taxable_value():
    inv = _inv("INV-001", txval=-100)
    errors = _validate([inv], "062026")
    assert any("negative" in e for e in errors)


# ---------------------------------------------------------------------------
# TallyImporter integration tests
# ---------------------------------------------------------------------------

def test_happy_path_imports_to_real_company(tmp_path):
    good_inv = _inv("INV-001", "2026-06-01")
    mock_client = MockTallyClient()
    exporter = MockTallyExporter({"STAGING_ACME": [good_inv]})
    backup = BackupManager(tmp_path / "backups")

    importer = TallyImporter(mock_client, exporter, backup)
    result = importer.import_xml("ACME", "ACME Enterprises", "<xml/>", "062026")

    assert len(result) == 1
    assert result[0].invoice_no == "INV-001"
    # Staging created and then deleted.
    assert "STAGING_ACME" in mock_client.created
    assert "STAGING_ACME" in mock_client.deleted
    # Real company received the import.
    assert "ACME Enterprises" in mock_client.imported
    # Backup was saved.
    assert len(backup.list_backups()) == 1


def test_validation_failure_does_not_touch_real_company(tmp_path):
    bad_inv = _inv("INV-001", "2026-05-01")  # Wrong month — May instead of June
    mock_client = MockTallyClient()
    exporter = MockTallyExporter({"STAGING_ACME": [bad_inv]})
    backup = BackupManager(tmp_path / "backups")

    importer = TallyImporter(mock_client, exporter, backup)
    with pytest.raises(ValidationError):
        importer.import_xml("ACME", "ACME Enterprises", "<xml/>", "062026")

    # Staging cleaned up.
    assert "STAGING_ACME" in mock_client.deleted
    # Real company never touched.
    assert "ACME Enterprises" not in mock_client.imported
    # No backup taken.
    assert backup.list_backups() == []


def test_staging_create_failure_does_not_touch_real_company(tmp_path):
    mock_client = MockTallyClient()
    mock_client.create_company = lambda name: (_ for _ in ()).throw(RuntimeError("Tally down"))

    exporter = MockTallyExporter({})
    backup = BackupManager(tmp_path / "backups")

    importer = TallyImporter(mock_client, exporter, backup)
    with pytest.raises(RuntimeError):
        importer.import_xml("ACME", "ACME Enterprises", "<xml/>", "062026")

    assert "ACME Enterprises" not in mock_client.imported
    assert backup.list_backups() == []


def test_staging_deleted_even_if_export_raises(tmp_path):
    class BrokenExporter(MockTallyExporter):
        def export_gstr1(self, company, period):
            raise RuntimeError("export boom")

    mock_client = MockTallyClient()
    exporter = BrokenExporter({})
    backup = BackupManager(tmp_path / "backups")

    importer = TallyImporter(mock_client, exporter, backup)
    with pytest.raises(RuntimeError):
        importer.import_xml("ACME", "ACME Enterprises", "<xml/>", "062026")

    assert "STAGING_ACME" in mock_client.deleted
