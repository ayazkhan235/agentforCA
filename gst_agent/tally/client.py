"""Low-level HTTP-XML transport to TallyPrime's gateway (default port 9000).

TallyPrime, with its HTTP server enabled, accepts TDL-formatted XML requests over
HTTP and returns XML. This client posts XML envelopes and returns the raw response
text; request building and parsing live in :mod:`exports` and :mod:`importer`.

Extended methods cover company management (create / delete) and data import/export
for the staging-based safe-import flow.
"""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger("gst_agent.tally.client")


class TallyError(RuntimeError):
    pass


class TallyClient:
    def __init__(self, base_url: str, timeout: float = 60.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def send(self, xml_request: str) -> str:
        """POST an XML request to Tally and return the XML response text."""
        try:
            resp = httpx.post(
                self._base_url,
                content=xml_request.encode("utf-8"),
                headers={"Content-Type": "application/xml"},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise TallyError(f"Tally gateway request failed: {exc}") from exc
        return resp.text

    # --- Company management ----------------------------------------------

    def create_company(self, name: str) -> None:
        """Create a new company in TallyPrime (used for staging)."""
        xml = (
            "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
            "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME>"
            "</REQUESTDESC><REQUESTDATA><TALLYMESSAGE xmlns:UDF='TallyUDF'>"
            f"<COMPANY Action='Create'><NAME>{_esc(name)}</NAME>"
            "<STARTINGFROM>20060401</STARTINGFROM>"
            "<BASECURRENCYSYMBOL>&#x20B9;</BASECURRENCYSYMBOL>"
            "<REMOTECMPINFO.LIST/></COMPANY>"
            "</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
        )
        resp = self.send(xml)
        log.debug("create_company %r response: %.200s", name, resp)

    def delete_company(self, name: str) -> None:
        """Delete a company from TallyPrime (used to clean up staging)."""
        xml = (
            "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
            "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME>"
            "</REQUESTDESC><REQUESTDATA><TALLYMESSAGE xmlns:UDF='TallyUDF'>"
            f"<COMPANY Action='Delete'><NAME>{_esc(name)}</NAME></COMPANY>"
            "</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
        )
        resp = self.send(xml)
        log.debug("delete_company %r response: %.200s", name, resp)

    # --- Data import / export --------------------------------------------

    def import_vouchers(self, company: str, xml_data: str) -> str:
        """Import voucher XML data into *company*. Returns the raw Tally response.

        ``xml_data`` is client-supplied and embedded into the request envelope,
        so it is validated first: DOCTYPE/ENTITY declarations are rejected and
        the fragment must be well-formed XML (checked under a wrapper root).
        """
        _validate_voucher_xml(xml_data)
        xml = (
            "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
            "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>"
            f"<STATICVARIABLES><SVCURRENTCOMPANY>{_esc(company)}</SVCURRENTCOMPANY>"
            "</STATICVARIABLES></REQUESTDESC>"
            f"<REQUESTDATA>{xml_data}</REQUESTDATA>"
            "</IMPORTDATA></BODY></ENVELOPE>"
        )
        return self.send(xml)

    def export_company_xml(self, company: str, timeout: float | None = None) -> str:
        """Export all vouchers for *company* as XML (used for backup).

        Uses a longer timeout since large companies take several minutes.
        The HTTP call blocks until Tally finishes — completion is implicit
        in the response arriving.
        """
        xml = (
            "<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER>"
            "<BODY><EXPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>"
            "<STATICVARIABLES>"
            f"<SVCURRENTCOMPANY>{_esc(company)}</SVCURRENTCOMPANY>"
            "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
            "</STATICVARIABLES></REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>"
        )
        try:
            resp = httpx.post(
                self._base_url,
                content=xml.encode("utf-8"),
                headers={"Content-Type": "application/xml"},
                timeout=timeout or self._timeout * 10,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise TallyError(f"Tally backup export failed: {exc}") from exc
        return resp.text


def _validate_voucher_xml(xml_data: str) -> None:
    """Reject client XML that could escape the envelope or smuggle entities."""
    from xml.etree import ElementTree as ET

    lowered = xml_data.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise TallyError("voucher XML rejected: DOCTYPE/ENTITY declarations not allowed")
    try:
        # Fragment may have multiple roots (a list of TALLYMESSAGE elements),
        # so well-formedness is checked under a wrapper element.
        ET.fromstring(f"<_wrap>{xml_data}</_wrap>")
    except ET.ParseError as exc:
        raise TallyError(f"voucher XML rejected: not well-formed ({exc})") from exc


def _esc(value: str) -> str:
    return (
        value
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("'", "&apos;")
        .replace('"', "&quot;")
    )
