"""Deterministic GST validation rules — the authoritative check.

These rules (not the LLM) decide what is a real problem. Each returns zero or more
:class:`ReviewIssue`. The AI layer only *summarises* these findings for the CA; it
never overrides them.

Checks implemented:
  - MISSING_GSTIN     : a B2B invoice with no counterparty GSTIN
  - INVALID_GSTIN     : counterparty GSTIN not in the 15-char GSTIN format
  - DUPLICATE_INVOICE : same invoice number appears more than once
  - MISSING_HSN       : invoice with no HSN code
  - B2B_AS_B2C        : has a valid GSTIN but is marked B2C
  - TAX_SPLIT_MISMATCH: both IGST and CGST/SGST present on one invoice
  - ITC_MISMATCH      : purchase register total vs GSTR-2B total differ (per-run)
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from ..ingestion.client_matcher import extract_gstins
from ..models import Invoice, ReviewIssue, Severity


def _valid_gstin(gstin: str | None) -> bool:
    return bool(gstin) and bool(extract_gstins(gstin))


def check_invoices(invoices: list[Invoice]) -> list[ReviewIssue]:
    issues: list[ReviewIssue] = []

    numbers = Counter(i.invoice_no for i in invoices if i.invoice_no)
    for number, count in numbers.items():
        if count > 1:
            issues.append(
                ReviewIssue(
                    code="DUPLICATE_INVOICE",
                    severity=Severity.ERROR,
                    message=f"Invoice number {number!r} appears {count} times",
                    invoice_no=number,
                )
            )

    for inv in invoices:
        is_b2b = inv.supply_type in {"b2b", "rcm", "export"}

        if is_b2b and not inv.counterparty_gstin:
            issues.append(
                ReviewIssue(
                    code="MISSING_GSTIN", severity=Severity.ERROR,
                    message=f"B2B invoice {inv.invoice_no} has no counterparty GSTIN",
                    invoice_no=inv.invoice_no,
                )
            )
        elif inv.counterparty_gstin and not _valid_gstin(inv.counterparty_gstin):
            issues.append(
                ReviewIssue(
                    code="INVALID_GSTIN", severity=Severity.ERROR,
                    message=f"Invoice {inv.invoice_no}: GSTIN "
                            f"{inv.counterparty_gstin!r} is not a valid GSTIN",
                    invoice_no=inv.invoice_no,
                )
            )

        if _valid_gstin(inv.counterparty_gstin) and inv.supply_type == "b2c":
            issues.append(
                ReviewIssue(
                    code="B2B_AS_B2C", severity=Severity.WARNING,
                    message=f"Invoice {inv.invoice_no} has a GSTIN but is marked B2C",
                    invoice_no=inv.invoice_no,
                )
            )

        if not inv.hsn:
            issues.append(
                ReviewIssue(
                    code="MISSING_HSN", severity=Severity.WARNING,
                    message=f"Invoice {inv.invoice_no} has no HSN code",
                    invoice_no=inv.invoice_no,
                )
            )

        if inv.igst > 0 and (inv.cgst > 0 or inv.sgst > 0):
            issues.append(
                ReviewIssue(
                    code="TAX_SPLIT_MISMATCH", severity=Severity.ERROR,
                    message=f"Invoice {inv.invoice_no} has both IGST and CGST/SGST",
                    invoice_no=inv.invoice_no,
                )
            )

    return issues


def check_itc(purchases: list[Invoice], gstr2b: list[Invoice],
              tolerance: Decimal = Decimal("1")) -> list[ReviewIssue]:
    """Compare total input tax in the purchase register vs GSTR-2B."""
    def total_tax(rows: list[Invoice]) -> Decimal:
        return sum((r.igst + r.cgst + r.sgst for r in rows), Decimal("0"))

    books = total_tax(purchases)
    portal = total_tax(gstr2b)
    diff = books - portal
    if abs(diff) > tolerance:
        return [
            ReviewIssue(
                code="ITC_MISMATCH", severity=Severity.WARNING,
                message=(
                    f"ITC mismatch: books ₹{books} vs GSTR-2B ₹{portal} "
                    f"(difference ₹{diff})"
                ),
                amount=diff,
            )
        ]
    return []
