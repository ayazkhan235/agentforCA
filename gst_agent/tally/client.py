"""Low-level HTTP-XML transport to TallyPrime's gateway (default port 9000).

TallyPrime, with its HTTP server enabled, accepts TDL-formatted XML requests over
HTTP and returns XML. This client just posts an XML envelope and returns the raw
response text; request building and parsing live in :mod:`exports`.
"""

from __future__ import annotations

import httpx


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
        except httpx.HTTPError as exc:  # network / gateway not reachable
            raise TallyError(f"Tally gateway request failed: {exc}") from exc
        return resp.text
