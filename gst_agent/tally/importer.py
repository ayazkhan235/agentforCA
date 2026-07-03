"""Safe Tally XML import: staging company → validate → backup real → import real.

Flow for a client's Tally XML attachment:
  1. Create STAGING_<CLIENT_CODE> company in TallyPrime
  2. Import client's XML into staging
  3. Pull GSTR-1 from staging to get the invoices
  4. Validate: invoice dates match declared period, no obvious corruption
  5. If validation fails → delete staging, raise ValidationError (real company untouched)
  6. If validation passes → export real company as backup → import same XML into real company
  7. Delete staging company
  8. Return invoices (from staging — real company now has matching data)

The backup is taken only AFTER staging validation passes, so no disk space is wasted
on rejected files.
"""

from __future__ import annotations

import calendar
import logging
from pathlib import Path
from typing import Protocol

from ..models import Invoice
from .backup import BackupManager
from .exports import MockTallyExporter, TallyExporter, parse_invoices

log = logging.getLogger("gst_agent.tally.importer")


class ValidationError(RuntimeError):
    """Raised when staging import data fails period / sanity checks."""


class TallyImporterClient(Protocol):
    """The subset of TallyClient the importer needs."""

    def create_company(self, name: str) -> None: ...
    def delete_company(self, name: str) -> None: ...
    def import_vouchers(self, company: str, xml_data: str) -> str: ...
    def export_company_xml(self, company: str, timeout: float | None = None) -> str: ...


class TallyImporter:
    def __init__(
        self,
        client: TallyImporterClient,
        tally_exporter: TallyExporter,
        backup_manager: BackupManager,
    ) -> None:
        self._client = client
        self._exporter = tally_exporter
        self._backup = backup_manager

    def import_xml(
        self,
        client_code: str,
        tally_company: str,
        xml_data: str,
        period: str,
    ) -> list[Invoice]:
        """Import *xml_data* safely. Returns the validated list of invoices.

        Raises ValidationError if the data doesn't pass period checks.
        The real Tally company is only touched if validation passes.
        """
        staging = f"STAGING_{client_code}"

        # Step 1-3: import to staging and pull invoices.
        try:
            log.info("creating staging company %r", staging)
            self._client.create_company(staging)
            self._client.import_vouchers(staging, xml_data)
            invoices = self._exporter.export_gstr1(staging, period)
        except Exception:
            self._safe_delete(staging)
            raise

        # Step 4: validate.
        errors = _validate(invoices, period)
        if errors:
            self._safe_delete(staging)
            raise ValidationError(
                f"Staging validation failed for {client_code} / {period}:\n"
                + "\n".join(f"  - {e}" for e in errors)
            )

        # Step 5-6: backup real company, then import.
        log.info("backing up real company %r before import", tally_company)
        backup_xml = self._client.export_company_xml(tally_company)
        self._backup.save(client_code, tally_company, period, backup_xml)

        log.info("importing into real company %r", tally_company)
        self._client.import_vouchers(tally_company, xml_data)

        # Step 7: clean up staging.
        self._safe_delete(staging)
        log.info("import complete for %s / %s (%d invoices)", client_code, period, len(invoices))
        return invoices

    def _safe_delete(self, company: str) -> None:
        try:
            self._client.delete_company(company)
        except Exception as exc:
            log.warning("could not delete staging company %r: %s", company, exc)


# --- Validation ----------------------------------------------------------

def _validate(invoices: list[Invoice], period: str) -> list[str]:
    """Return a list of error strings; empty = all good."""
    errors: list[str] = []

    if not invoices:
        errors.append("No invoices found in the imported data.")
        return errors

    mm = int(period[:2])
    yyyy = int(period[2:])
    last_day = calendar.monthrange(yyyy, mm)[1]

    wrong_period: list[str] = []
    duplicate_check: set[str] = set()
    duplicates: list[str] = []

    for inv in invoices:
        # Period date check.
        if inv.invoice_date:
            d = inv.invoice_date
            if not (d.year == yyyy and d.month == mm):
                wrong_period.append(f"{inv.invoice_no} ({d.date()})")

        # Duplicate invoice number check.
        if inv.invoice_no:
            if inv.invoice_no in duplicate_check:
                duplicates.append(inv.invoice_no)
            duplicate_check.add(inv.invoice_no)

        # Negative amounts.
        for field, val in [("taxable_value", inv.taxable_value), ("igst", inv.igst),
                           ("cgst", inv.cgst), ("sgst", inv.sgst)]:
            if val < 0:
                errors.append(f"Invoice {inv.invoice_no}: negative {field} ({val})")

    if wrong_period:
        sample = wrong_period[:3]
        errors.append(
            f"{len(wrong_period)} invoice(s) have dates outside {period}: "
            + ", ".join(sample)
            + (" ..." if len(wrong_period) > 3 else "")
        )
    if duplicates:
        errors.append(f"Duplicate invoice numbers: {', '.join(set(duplicates))}")

    return errors


# --- Mock for offline tests ----------------------------------------------

class MockTallyImporter:
    """Returns canned invoices without touching any Tally instance."""

    def __init__(self, invoices_by_company: dict[str, list[Invoice]] | None = None) -> None:
        self._by_company = invoices_by_company or {}
        self.imported: dict[str, str] = {}   # company → xml_data (for assertions)

    def import_xml(
        self,
        client_code: str,
        tally_company: str,
        xml_data: str,
        period: str,
    ) -> list[Invoice]:
        self.imported[tally_company] = xml_data
        return list(self._by_company.get(tally_company, []))
