# Virtual GST Executive

API-first GST-filing automation for a CA firm. It reads client emails, exports GST
reports from **TallyPrime** over its HTTP-XML gateway, reconciles against **GSTR-2B**
via a **GSP (GST Suvidha Provider) API**, runs deterministic validation plus a
Claude-assisted exception summary, and stops for **CA approval before filing**.

No UI screen-clicking: every integration is an API. Nothing files automatically — the
pipeline hard-stops at `AWAITING_APPROVAL` until a CA approves in the dashboard.

## Why API-first

| Step | How |
|------|-----|
| Email | Gmail API (read-only) |
| Tally | HTTP-XML gateway on port 9000 (no PyAutoGUI) |
| GST filing / GSTR-2B | GSP REST API behind a swappable `GstProvider` interface |
| AI review | Anthropic Claude API (advisory only; rules engine is authoritative) |
| Notify | Email (SMTP) or WhatsApp Business API |

The whole thing runs as a **local service on a Windows PC inside the firm's LAN** (it
must, to reach Tally on the network). Sensitive data stays on-premise.

## Architecture

```
Gmail API ─► ingest (match client, file attachments)
          ─► Tally HTTP-XML ─► export GSTR-1
          ─► GSP API        ─► fetch GSTR-2B
          ─► rules + Claude ─► exception report
          ─► GSP stage      ─► AWAITING_APPROVAL  ◄── hard stop
          ─► CA clicks Approve ─► GSP file ─► notify
```

Modules: `ingestion/`, `tally/`, `gst/`, `review/`, `notify/`, `orchestrator.py`,
`dashboard/`. Each external integration sits behind an interface with a mock, so the
whole pipeline runs offline for development and CI.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # then fill in credentials
```

Key `.env` choices:
- `GSP_PROVIDER=mock` (default) runs offline; set to a real GSP once licensed.
- `GSP_SANDBOX=true` — keep this until go-live; it points filing at the GSP sandbox.
- Leave `ANTHROPIC_API_KEY` blank to run without AI (emails then fall back to
  deterministic matching + quarantine).

## Run

```bash
python -m gst_agent.main ingest    --period 062026   # fetch mail, file, queue jobs
python -m gst_agent.main process   --period 062026   # export + reconcile + stage
python -m gst_agent.main dashboard                    # review UI at http://127.0.0.1:8000
```

In the dashboard the CA reviews each job's exceptions and clicks **Approve & File**
(disabled while any ERROR-severity issue is unresolved). Emails that couldn't be
matched to a client appear under **Unmatched Emails** for one-click assignment — the
sender is then remembered for next month.

## Email → client matching (accuracy)

Matching never guesses silently:
1. deterministic signals first (learned sender, sender address, GSTIN in body, subject
   keyword) — effectively 100% when they fire;
2. Claude fallback for ambiguous mail, with a confidence gate;
3. anything below the threshold is **quarantined** for manual assignment, not filed.

## Testing

```bash
pytest
```

The suite runs fully offline (mock mail / Tally / GSP) and covers the matcher's
confidence gate, the validation rules, persistence, Tally XML parsing, and the
end-to-end approval-gate flow (including that nothing files before approval).

## Status & next steps

Phases 0–1 (foundations + ingestion) and the offline end-to-end skeleton are complete
and tested. Before go-live:
- License a GSP and add `gst/gsp_<vendor>.py` implementing `GstProvider`;
- Validate the Tally GSTR-1 XML schema against a live TallyPrime (Phase 2 integration);
- Confirm email platform (Gmail vs Outlook) and notification channel.

## Guardrails

- Human-in-the-loop is enforced in code — no path auto-files.
- Idempotent + resumable — re-running a period updates the same job.
- The LLM never decides tax liability; the deterministic rules engine does.
