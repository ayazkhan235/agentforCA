"""Parse a GSTR-1 JSON file (exported from TallyPrime or the GST portal) into Invoices.

Handles the government's standard GSTR-1 JSON schema:
  {
    "gstin": "27ABCDE...",
    "fp":    "062026",          ← filing period MMYYYY
    "b2b":   [ { "ctin": ..., "inv": [ { "inum": ..., "idt": ..., ... } ] } ],
    "b2cs":  [ ... ],           ← B2C small
    "exp":   [ ... ],           ← exports
    ...
  }

Also accepts a simplified flat list under "invoices" key (Tally's own JSON export).
Unknown sections are silently skipped — the rules engine flags missing data.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..models import Invoice


def parse_gstr1_json(path: Path) -> list[Invoice]:
    """Parse *path* and return a list of Invoice models."""
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)

    invoices: list[Invoice] = []

    # --- Government GSTR-1 format ---
    # B2B invoices
    for party in data.get("b2b", []):
        ctin = party.get("ctin", "")
        for inv in party.get("inv", []):
            invoices.extend(_parse_b2b_invoice(inv, ctin))

    # B2C small (no counterparty GSTIN — domestic small buyers)
    for item in data.get("b2cs", []):
        invoices.append(_parse_b2cs_item(item))

    # Exports
    for item in data.get("exp", []):
        for inv in item.get("inv", []):
            invoices.append(_parse_export_invoice(inv))

    # --- Tally flat "invoices" format ---
    for inv in data.get("invoices", []):
        invoices.append(_parse_flat_invoice(inv))

    return [i for i in invoices if i is not None]


def _parse_b2b_invoice(inv: dict, ctin: str) -> list[Invoice]:
    """One B2B invoice can have multiple line items (HSN codes)."""
    base = dict(
        invoice_no=inv.get("inum", ""),
        invoice_date=_parse_date(inv.get("idt", "")),
        counterparty_gstin=ctin or None,
        supply_type="b2b",
        direction="sales",
    )
    items = inv.get("itms", [])
    if not items:
        return [Invoice(**base)]

    result = []
    for item in items:
        det = item.get("itm_det", item)
        result.append(Invoice(
            **base,
            taxable_value=_dec(det.get("txval")),
            igst=_dec(det.get("iamt")),
            cgst=_dec(det.get("camt")),
            sgst=_dec(det.get("samt")),
            hsn=str(item.get("num", "")) or None,
        ))
    return result


def _parse_b2cs_item(item: dict) -> Invoice:
    return Invoice(
        invoice_no=f"B2CS-{item.get('pos','')}-{item.get('rt','')}",
        taxable_value=_dec(item.get("txval")),
        igst=_dec(item.get("iamt")),
        cgst=_dec(item.get("camt")),
        sgst=_dec(item.get("samt")),
        supply_type="b2c",
        direction="sales",
    )


def _parse_export_invoice(inv: dict) -> Invoice:
    return Invoice(
        invoice_no=inv.get("inum", ""),
        invoice_date=_parse_date(inv.get("idt", "")),
        taxable_value=_dec(inv.get("txval")),
        igst=_dec(inv.get("iamt")),
        supply_type="export",
        direction="sales",
    )


def _parse_flat_invoice(inv: dict) -> Invoice:
    return Invoice(
        invoice_no=inv.get("invoice_no") or inv.get("inum", ""),
        invoice_date=_parse_date(inv.get("date") or inv.get("idt", "")),
        counterparty_gstin=inv.get("gstin") or inv.get("ctin") or None,
        counterparty_name=inv.get("party") or inv.get("party_name") or None,
        taxable_value=_dec(inv.get("taxable_value") or inv.get("txval")),
        igst=_dec(inv.get("igst") or inv.get("iamt")),
        cgst=_dec(inv.get("cgst") or inv.get("camt")),
        sgst=_dec(inv.get("sgst") or inv.get("samt")),
        hsn=str(inv.get("hsn") or "") or None,
        supply_type=(inv.get("supply_type") or "b2b").lower(),
        direction="sales",
    )


def _dec(value) -> Decimal:
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return Decimal("0")


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None
