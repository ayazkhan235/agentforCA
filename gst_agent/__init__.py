"""Virtual GST Executive — API-first GST filing automation for a CA firm.

The package is organised as adapters behind interfaces:

- ``ingestion``  — pull client emails, identify the client, file attachments.
- ``tally``      — export GST reports from TallyPrime over its HTTP-XML gateway.
- ``gst``        — talk to a GSP (GST Suvidha Provider) REST API (validate, fetch
                   GSTR-2B, stage/file returns).
- ``review``     — deterministic rules + Claude-assisted exception summaries.
- ``notify``     — email / WhatsApp completion summaries.
- ``orchestrator`` — the per-client pipeline with a human-approval gate.

Nothing files a return automatically: the pipeline stops at ``AWAITING_APPROVAL``
until a CA approves it in the dashboard.
"""

__version__ = "0.1.0"
