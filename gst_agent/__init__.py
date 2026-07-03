"""Virtual GST Executive — GSTR-1 preparation automation for a CA firm.

The package is organised as adapters behind interfaces:

- ``ingestion``  — pull client emails, identify the client, file attachments,
                   detect file format (GSTR-1 JSON / Tally XML / Excel).
- ``tally``      — TallyPrime over its HTTP-XML gateway: export GSTR-1 data,
                   staging-validated imports, rolling 3-month backups.
- ``review``     — deterministic pre-validation rules + optional Claude-assisted
                   exception summaries.
- ``notify``     — plain email / WhatsApp notifications to the CA.
- ``gst``        — TaxPower Excel export (the Option A deliverable) and a dormant
                   GSP adapter (``provider_gstzen.py``) for the Option B API route.
- ``orchestrator`` — the per-client pipeline: ingest → extract → pre-validate →
                   write TaxPower import file → notify.

This system never files a return and never touches the GST portal (Option A):
the CA imports the generated Excel into TaxPower GST, which fetches GSTR-2B,
reconciles, and files under the CA's DSC/EVC signature.
"""

__version__ = "0.1.0"
