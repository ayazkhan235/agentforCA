"""Entrypoint: build the pipeline from settings and expose CLI + dashboard.

Usage::

    python -m gst_agent.main ingest   --period 062026    # fetch mail, file, queue
    python -m gst_agent.main process  --period 062026    # export + reconcile + stage
    python -m gst_agent.main dashboard                    # serve the review UI

Wiring is driven entirely by ``.env`` (see ``.env.example``). With defaults
(GSP_PROVIDER=mock, no ANTHROPIC_API_KEY) it runs fully offline for development.
"""

from __future__ import annotations

import argparse
import logging

from .config import get_settings
from .db import Database
from .gst.provider import get_provider
from .notify import NullNotifier
from .orchestrator import Orchestrator
from .review.ai_review import AiReviewer
from .tally.client import TallyClient
from .tally.exports import HttpTallyExporter


def build_orchestrator(db: Database) -> Orchestrator:
    s = get_settings()

    from .ingestion.email_gmail import GmailMailSource

    mail = GmailMailSource(str(s.gmail_credentials_path), str(s.gmail_token_path))
    tally = HttpTallyExporter(TallyClient(s.tally_url))
    gsp = get_provider(s)
    reviewer = AiReviewer(
        s.anthropic_api_key,
        classify_model=s.ai_classify_model,
        review_model=s.ai_review_model,
    ) if s.anthropic_api_key else None
    notifier = _build_notifier(s)

    return Orchestrator(
        db, str(s.files_root), mail, tally, gsp,
        reviewer=reviewer, notifier=notifier,
        match_threshold=s.client_match_confidence_threshold,
    )


def _build_notifier(s):
    if s.notify_channel == "email" and s.smtp_host and s.notify_to:
        from .notify.email import EmailNotifier

        return EmailNotifier(
            s.smtp_host, s.smtp_port, s.smtp_user, s.smtp_password,
            s.smtp_from, s.notify_to,
        )
    if s.notify_channel == "whatsapp" and s.whatsapp_phone_id and s.notify_to:
        from .notify.whatsapp import WhatsAppNotifier

        return WhatsAppNotifier(s.whatsapp_phone_id, s.whatsapp_token, s.notify_to)
    return NullNotifier()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    s = get_settings()

    parser = argparse.ArgumentParser(prog="gst_agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="fetch mail, file attachments, queue jobs")
    p_ingest.add_argument("--period", required=True, help="MMYYYY, e.g. 062026")

    p_proc = sub.add_parser("process", help="export from Tally, reconcile, stage")
    p_proc.add_argument("--period", required=True)
    p_proc.add_argument("--client", help="process a single client code only")

    sub.add_parser("dashboard", help="serve the review dashboard on localhost")

    args = parser.parse_args()
    db = Database(s.db_path)

    if args.command == "ingest":
        orch = build_orchestrator(db)
        jobs = orch.ingest(args.period, query=s.gmail_query)
        print(f"Ingested {len(jobs)} job(s); "
              f"{len(db.list_quarantine())} email(s) quarantined.")
    elif args.command == "process":
        orch = build_orchestrator(db)
        codes = [args.client] if args.client else [c.code for c in db.list_clients()]
        for code in codes:
            job = db.get_job(f"{code}:{args.period}")
            if job is None:
                continue
            result = orch.process_job(job.id)
            print(f"{result.id}: {result.status.value} "
                  f"({len(result.issues)} issue(s))")
    elif args.command == "dashboard":
        import uvicorn

        from .dashboard.app import create_app

        app = create_app(db, build_orchestrator(db))
        uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
