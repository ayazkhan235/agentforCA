"""Tests for the standard Excel template parser."""

from decimal import Decimal
from pathlib import Path

import pytest

from gst_agent.ingestion.excel_parser import parse_excel_template


def _write_template(path: Path, rows: list[list]) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append([
        "Invoice No", "Date", "Party Name", "GSTIN", "HSN",
        "Taxable Value", "IGST", "CGST", "SGST", "Supply Type",
    ])
    for row in rows:
        ws.append(row)
    wb.save(str(path))


def test_parse_single_b2b_invoice(tmp_path):
    f = tmp_path / "sales.xlsx"
    _write_template(f, [
        ["INV-001", "01/06/2026", "ABC Ltd", "27ABCDE1234F1Z5", "9983",
         10000, 0, 900, 900, "B2B"],
    ])
    invoices = parse_excel_template(f)
    assert len(invoices) == 1
    inv = invoices[0]
    assert inv.invoice_no == "INV-001"
    assert inv.taxable_value == Decimal("10000")
    assert inv.cgst == Decimal("900")
    assert inv.sgst == Decimal("900")
    assert inv.supply_type == "b2b"


def test_blank_invoice_no_rows_skipped(tmp_path):
    f = tmp_path / "sales.xlsx"
    _write_template(f, [
        ["INV-001", "01/06/2026", "ABC", "27ABCDE1234F1Z5", "9983", 1000, 0, 90, 90, "B2B"],
        [None, None, None, None, None, None, None, None, None, None],  # blank row
        ["Total", None, None, None, None, 1000, 0, 90, 90, None],     # total row — no inv no
    ])
    invoices = parse_excel_template(f)
    assert len(invoices) == 1


def test_case_insensitive_supply_type(tmp_path):
    f = tmp_path / "s.xlsx"
    _write_template(f, [
        ["INV-001", "01/06/2026", "X", "27ABCDE1234F1Z5", "9983", 1000, 1800, 0, 0, "b2b"],
    ])
    inv = parse_excel_template(f)[0]
    assert inv.supply_type == "b2b"


def test_unknown_supply_type_defaults_to_b2b(tmp_path):
    f = tmp_path / "s.xlsx"
    _write_template(f, [
        ["INV-001", "01/06/2026", "X", None, None, 1000, 0, 90, 90, "OTHER"],
    ])
    inv = parse_excel_template(f)[0]
    assert inv.supply_type == "b2b"


def test_empty_file_returns_empty(tmp_path):
    from openpyxl import Workbook
    f = tmp_path / "empty.xlsx"
    wb = Workbook(); wb.active.append(["Invoice No"]); wb.save(str(f))
    assert parse_excel_template(f) == []
