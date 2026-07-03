"""GSTzen GSP adapter — DORMANT (Option B / API route).

THIS FILE IS NOT USED in the default Option A (TaxPower) flow.

When to enable:
    Option A (current default): CA imports TaxPower Excel, TaxPower fetches GSTR-2B
        and reconciles itself. This file is not needed.
    Option B (API route): If the CA agrees to use GSTzen credentials, enable this
        adapter to fetch GSTR-2B automatically and stage/file via the GSP API.
        Note: TaxPower will STILL fetch GSTR-2B independently when the CA opens
        the return — so fetching here only adds value for early mismatch alerts
        emailed to the CA BEFORE they open TaxPower. Weigh the per-call API cost
        against this benefit.

To activate:
    1. Set GSP_PROVIDER=gstzen in .env
    2. Add GSTZEN_USERNAME, GSTZEN_PASSWORD, GSTZEN_CLIENT_ID to .env
    3. Wire this class into gst/provider.py get_provider() factory
    4. Restore the approve_and_file flow in orchestrator.py

GSTzen API docs: https://developer.gstzen.in/
Per-call cost: approx ₹2–5 per GSTR-2B fetch depending on plan.
"""

from __future__ import annotations

import os
from decimal import Decimal

import requests

from ..models import Invoice, ReturnDraft


class GstZenProvider:
    """GSTzen GSP adapter implementing fetch_gstr2b, stage_return, file_return."""

    BASE_URL = "https://api.gstzen.in/v1"

    def __init__(
        self,
        username: str | None = None,
        password: str | None = None,
        client_id: str | None = None,
    ) -> None:
        self._username = username or os.environ["GSTZEN_USERNAME"]
        self._password = password or os.environ["GSTZEN_PASSWORD"]
        self._client_id = client_id or os.environ["GSTZEN_CLIENT_ID"]
        self._token: str | None = None

    # --- auth -----------------------------------------------------------
    def _get_token(self) -> str:
        if self._token:
            return self._token
        resp = requests.post(
            f"{self.BASE_URL}/auth/login",
            json={"username": self._username, "password": self._password,
                  "client_id": self._client_id},
            timeout=30,
        )
        resp.raise_for_status()
        self._token = resp.json()["access_token"]
        return self._token

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._get_token()}",
                "Content-Type": "application/json"}

    # --- GstProvider interface ------------------------------------------
    def validate_gstin(self, gstin: str) -> bool:
        resp = requests.get(
            f"{self.BASE_URL}/taxpayer/{gstin}",
            headers=self._headers(),
            timeout=15,
        )
        return resp.status_code == 200

    def fetch_gstr2b(self, gstin: str, period: str) -> list[Invoice]:
        """Fetch GSTR-2B from GST portal via GSTzen.

        NOTE: Only useful for early ITC mismatch alerts emailed before CA opens
        TaxPower. TaxPower fetches GSTR-2B independently using its own portal
        credentials — this call does NOT update TaxPower's database.
        """
        resp = requests.get(
            f"{self.BASE_URL}/returns/gstr2b",
            headers=self._headers(),
            params={"gstin": gstin, "ret_period": period},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        invoices: list[Invoice] = []
        for b2b in data.get("data", {}).get("docdata", {}).get("b2b", []):
            for inv in b2b.get("inv", []):
                for itm in inv.get("itms", []):
                    detail = itm.get("itm_det", {})
                    invoices.append(Invoice(
                        invoice_no=inv.get("inum", ""),
                        counterparty_gstin=b2b.get("ctin"),
                        taxable_value=Decimal(str(detail.get("txval", 0))),
                        igst=Decimal(str(detail.get("iamt", 0))),
                        cgst=Decimal(str(detail.get("camt", 0))),
                        sgst=Decimal(str(detail.get("samt", 0))),
                        direction="purchase",
                    ))
        return invoices

    def stage_return(self, draft: ReturnDraft, gstin: str) -> ReturnDraft:
        """Save (not file) the GSTR-1 draft at GSTzen. Returns draft with reference."""
        payload = {
            "gstin": gstin,
            "ret_period": draft.period,
            "invoices": [inv.model_dump(mode="json") for inv in draft.invoices],
        }
        resp = requests.post(
            f"{self.BASE_URL}/returns/gstr1/save",
            headers=self._headers(),
            json=payload,
            timeout=60,
        )
        resp.raise_for_status()
        ref = (resp.json().get("reference_id") or "").strip()
        if not ref:
            raise RuntimeError("GSTzen stage_return returned no reference_id")
        return draft.model_copy(update={"gsp_reference": ref})

    def file_return(self, draft: ReturnDraft, gstin: str) -> str:
        """File the previously-staged GSTR-1. Returns ARN. CA must have approved first."""
        if not draft.gsp_reference:
            raise RuntimeError("stage_return must be called before file_return")
        resp = requests.post(
            f"{self.BASE_URL}/returns/gstr1/file",
            headers=self._headers(),
            json={"gstin": gstin, "reference_id": draft.gsp_reference,
                  "ret_period": draft.period},
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json().get("arn", "")
