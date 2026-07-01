"""Fallback adapter: hand off to GST TaxPower via its Excel import.

Used only if the firm prefers routing a return through their existing GST TaxPower
software instead of filing GSP-direct. It writes the GSTR-1 into TaxPower's expected
Excel layout; the CA then imports/validates/files inside TaxPower.

This is a *staging* adapter — it never files. It implements the parts of ``GstProvider``
that make sense (stage = write the Excel); ``file_return`` is intentionally not
supported here because filing happens inside TaxPower.
"""

from __future__ import annotations

from pathlib import Path

from ..models import Invoice, ReturnDraft


class TaxPowerExcelExporter:
    def __init__(self, output_dir: str | Path) -> None:
        self.output_dir = Path(output_dir)

    def write_gstr1(self, draft: ReturnDraft, client_code: str) -> Path:
        """Write the draft's invoices into a TaxPower-importable .xlsx and return path."""
        from openpyxl import Workbook

        self.output_dir.mkdir(parents=True, exist_ok=True)
        wb = Workbook()
        ws = wb.active
        ws.title = "GSTR1"
        ws.append(
            [
                "Invoice No", "Invoice Date", "GSTIN", "Party", "Taxable Value",
                "IGST", "CGST", "SGST", "Rate", "HSN", "Supply Type",
            ]
        )
        for inv in draft.invoices:
            ws.append(
                [
                    inv.invoice_no,
                    inv.invoice_date.date().isoformat() if inv.invoice_date else "",
                    inv.counterparty_gstin or "",
                    inv.counterparty_name or "",
                    float(inv.taxable_value),
                    float(inv.igst),
                    float(inv.cgst),
                    float(inv.sgst),
                    float(inv.rate) if inv.rate is not None else "",
                    inv.hsn or "",
                    inv.supply_type,
                ]
            )
        dest = self.output_dir / f"{client_code}_GSTR1_{draft.period}.xlsx"
        wb.save(dest)
        return dest

    @staticmethod
    def unsupported_reason() -> str:
        return "TaxPower Excel adapter stages only; filing happens inside TaxPower."


# Convenience for readers looking for typed invoices in the module namespace.
__all__ = ["TaxPowerExcelExporter", "Invoice", "ReturnDraft"]
