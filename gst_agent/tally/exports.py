"""Build Tally export requests and parse the responses into :class:`Invoice` models.

``TallyExporter`` is the interface the pipeline uses. ``HttpTallyExporter`` drives a
real Tally over :class:`TallyClient`; ``MockTallyExporter`` returns canned invoices so
the pipeline is testable offline.

Note: the exact TDL/XML report schema is refined against a live TallyPrime during
Phase 2 integration testing (see the plan). The request envelope and parser here cover
the common voucher-register shape; the interface insulates the rest of the pipeline
from schema tweaks.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Protocol
from xml.etree import ElementTree as ET

from ..models import Invoice
from .client import TallyClient


class TallyExporter(Protocol):
    def export_gstr1(self, company: str, period: str) -> list[Invoice]: ...


def build_gstr1_request(company: str, period: str) -> str:
    """Build a TDL XML export request for a GSTR-1 (sales register) for a period.

    ``period`` is "MMYYYY"; Tally wants DD-MMM-YYYY range bounds.
    """
    from_date, to_date = _period_bounds(period)
    return (
        '<ENVELOPE>'
        '<HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>'
        '<BODY><EXPORTDATA><REQUESTDESC>'
        '<REPORTNAME>GSTR-1</REPORTNAME>'
        '<STATICVARIABLES>'
        f'<SVCURRENTCOMPANY>{_esc(company)}</SVCURRENTCOMPANY>'
        f'<SVFROMDATE>{from_date}</SVFROMDATE>'
        f'<SVTODATE>{to_date}</SVTODATE>'
        '<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>'
        '</STATICVARIABLES>'
        '</REQUESTDESC></EXPORTDATA></BODY>'
        '</ENVELOPE>'
    )


def parse_invoices(xml_text: str, direction: str = "sales") -> list[Invoice]:
    """Parse Tally's XML voucher export into Invoice models.

    Tolerant of missing fields — anything absent defaults to zero / None so the rules
    engine (not the parser) decides what's an issue.
    """
    invoices: list[Invoice] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return invoices

    for voucher in root.iter("VOUCHER"):
        inv = Invoice(
            invoice_no=_text(voucher, "VOUCHERNUMBER") or _text(voucher, "REFERENCE") or "",
            counterparty_gstin=_text(voucher, "PARTYGSTIN") or _text(voucher, "GSTIN"),
            counterparty_name=_text(voucher, "PARTYNAME") or _text(voucher, "PARTYLEDGERNAME"),
            taxable_value=_dec(voucher, "TAXABLEVALUE"),
            igst=_dec(voucher, "IGSTAMOUNT"),
            cgst=_dec(voucher, "CGSTAMOUNT"),
            sgst=_dec(voucher, "SGSTAMOUNT"),
            hsn=_text(voucher, "HSNCODE"),
            supply_type=(_text(voucher, "SUPPLYTYPE") or "b2b").lower(),
            direction=direction,
        )
        invoices.append(inv)
    return invoices


class HttpTallyExporter:
    def __init__(self, client: TallyClient) -> None:
        self._client = client

    def export_gstr1(self, company: str, period: str) -> list[Invoice]:
        xml = self._client.send(build_gstr1_request(company, period))
        return parse_invoices(xml, direction="sales")


class MockTallyExporter:
    """Returns canned invoices; ``by_company`` maps a Tally company to its invoices."""

    def __init__(self, by_company: dict[str, list[Invoice]] | None = None) -> None:
        self._by_company = by_company or {}

    def export_gstr1(self, company: str, period: str) -> list[Invoice]:
        return list(self._by_company.get(company, []))


# --- helpers -------------------------------------------------------------
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _period_bounds(period: str) -> tuple[str, str]:
    month = int(period[:2])
    year = int(period[2:])
    last_day = _days_in_month(month, year)
    mon = _MONTHS[month - 1]
    return f"1-{mon}-{year}", f"{last_day}-{mon}-{year}"


def _days_in_month(month: int, year: int) -> int:
    import calendar

    return calendar.monthrange(year, month)[1]


def _text(el: ET.Element, tag: str) -> str | None:
    found = el.find(tag)
    return found.text.strip() if found is not None and found.text else None


def _dec(el: ET.Element, tag: str) -> Decimal:
    raw = _text(el, tag)
    if not raw:
        return Decimal("0")
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return Decimal("0")


def _esc(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
