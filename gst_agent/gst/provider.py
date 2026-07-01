"""The ``GstProvider`` interface and a factory to construct the configured one.

All GST-portal interaction goes through this interface so the concrete GSP (ClearTax /
Masters India / IRIS / MasterGST / WhiteBooks) is a swappable adapter, not baked into
the pipeline. A ``MockGstProvider`` backs offline dev and tests.

Critical safety property: ``stage_return`` only *stages* a return at the GSP; nothing
here files to the live portal until ``file_return`` is called, and the orchestrator
only calls that after an explicit CA approval.
"""

from __future__ import annotations

from typing import Protocol

from ..models import Invoice, ReturnDraft


class GstProvider(Protocol):
    def validate_gstin(self, gstin: str) -> bool: ...

    def fetch_gstr2b(self, gstin: str, period: str) -> list[Invoice]: ...

    def stage_return(self, draft: ReturnDraft, gstin: str) -> ReturnDraft:
        """Upload the draft to the GSP (saved, NOT filed). Returns draft w/ reference."""
        ...

    def file_return(self, draft: ReturnDraft, gstin: str) -> str:
        """File the previously-staged return. Returns an ARN. Requires CA approval."""
        ...


def get_provider(settings) -> GstProvider:
    """Construct the GstProvider named by ``settings.gsp_provider``."""
    name = (settings.gsp_provider or "mock").lower()
    if name == "mock":
        return MockGstProvider()
    # Real adapters (cleartax/mastersindia/iris/...) are added as gsp_<vendor>.py
    # modules implementing GstProvider; wire them here once a GSP is licensed.
    raise NotImplementedError(
        f"GSP adapter '{name}' not implemented yet. Set GSP_PROVIDER=mock for dev, "
        f"or add gst/gsp_{name}.py implementing GstProvider."
    )


class MockGstProvider:
    """In-memory GSP: validates GSTIN format, returns canned 2B, stages/files locally."""

    def __init__(self, gstr2b: dict[str, list[Invoice]] | None = None) -> None:
        self._gstr2b = gstr2b or {}
        self.filed: dict[str, ReturnDraft] = {}

    def validate_gstin(self, gstin: str) -> bool:
        from ..ingestion.client_matcher import extract_gstins

        return bool(extract_gstins(gstin))

    def fetch_gstr2b(self, gstin: str, period: str) -> list[Invoice]:
        return list(self._gstr2b.get(f"{gstin}:{period}", []))

    def stage_return(self, draft: ReturnDraft, gstin: str) -> ReturnDraft:
        ref = f"MOCK-STAGED-{gstin}-{draft.period}"
        return draft.model_copy(update={"gsp_reference": ref})

    def file_return(self, draft: ReturnDraft, gstin: str) -> str:
        if not draft.gsp_reference:
            raise RuntimeError("return must be staged before filing")
        arn = f"MOCK-ARN-{gstin}-{draft.period}"
        self.filed[arn] = draft
        return arn
