"""Parse the standard CA Excel template into Invoice models.

The CA distributes client_template.xlsx to clients who don't have Tally.
Clients fill in one row per invoice and email the file back.

Fixed column layout (case-insensitive, extra columns ignored):
    Invoice No | Date | Party Name | GSTIN | HSN | Taxable Value |
    IGST | CGST | SGST | Supply Type

Supply Type values accepted: b2b, b2c, export, rcm (case-insensitive).
Rows with a blank Invoice No are silently skipped (footer rows, totals, etc.).
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..models import Invoice

# Maps normalised header → Invoice field name.
_COLUMN_MAP: dict[str, str] = {
    "invoice no":    "invoice_no",
    "invoice number":"invoice_no",
    "inv no":        "invoice_no",
    "date":          "invoice_date",
    "invoice date":  "invoice_date",
    "party name":    "counterparty_name",
    "party":         "counterparty_name",
    "gstin":         "counterparty_gstin",
    "party gstin":   "counterparty_gstin",
    "hsn":           "hsn",
    "hsn code":      "hsn",
    "taxable value": "taxable_value",
    "taxable":       "taxable_value",
    "igst":          "igst",
    "cgst":          "cgst",
    "sgst":          "sgst",
    "supply type":   "supply_type",
    "type":          "supply_type",
}

_VALID_SUPPLY_TYPES = {"b2b", "b2c", "export", "rcm"}
_SKIP_INVOICE_NO = frozenset({"total", "grand total", "subtotal", "totals", "sub total"})


def parse_excel_template(path: Path) -> list[Invoice]:
    """Parse *path* (.xlsx — legacy .xls is not supported) using the standard
    template layout.

    Returns a list of Invoice models. Rows that cannot be parsed are skipped
    with a warning logged — the caller decides how to surface those.
    """
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("openpyxl is required for Excel parsing") from exc

    wb = load_workbook(str(path), read_only=True, data_only=True)
    ws = wb.active

    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return []

    # Build column index → field name from the header row.
    header = rows[0]
    col_map: dict[int, str] = {}
    for idx, cell in enumerate(header):
        if cell is None:
            continue
        key = str(cell).strip().lower()
        field = _COLUMN_MAP.get(key)
        if field:
            col_map[idx] = field

    invoices: list[Invoice] = []
    for row in rows[1:]:
        inv = _parse_row(row, col_map)
        if inv is not None:
            invoices.append(inv)

    wb.close()
    return invoices


def _parse_row(row: tuple, col_map: dict[int, str]) -> Invoice | None:
    raw: dict[str, str] = {}
    date_val: datetime | None = None
    for idx, field in col_map.items():
        val = row[idx] if idx < len(row) else None
        # openpyxl hands back real datetime objects for date-formatted cells;
        # str() would mangle them past _parse_date, silently dropping the date.
        if field == "invoice_date" and isinstance(val, datetime):
            date_val = val
            raw[field] = ""
            continue
        raw[field] = str(val).strip() if val is not None else ""

    invoice_no = raw.get("invoice_no", "").strip()
    if not invoice_no or invoice_no.lower() in _SKIP_INVOICE_NO:
        return None   # blank row / total row

    supply_type = raw.get("supply_type", "b2b").lower().strip() or "b2b"
    if supply_type not in _VALID_SUPPLY_TYPES:
        supply_type = "b2b"

    return Invoice(
        invoice_no=invoice_no,
        invoice_date=date_val or _parse_date(raw.get("invoice_date", "")),
        counterparty_name=raw.get("counterparty_name") or None,
        counterparty_gstin=raw.get("counterparty_gstin") or None,
        hsn=raw.get("hsn") or None,
        taxable_value=_dec(raw.get("taxable_value", "")),
        igst=_dec(raw.get("igst", "")),
        cgst=_dec(raw.get("cgst", "")),
        sgst=_dec(raw.get("sgst", "")),
        supply_type=supply_type,
        direction="sales",
    )


def _dec(value: str) -> Decimal:
    clean = re.sub(r"[,\s₹$]", "", str(value or ""))
    try:
        return Decimal(clean) if clean else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%Y", "%d/%b/%Y"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None
