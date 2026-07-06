"""Entrypoint: build the pipeline from settings and expose CLI subcommands.

Usage::

    python -m gst_agent.main ingest     [--period MMYYYY]   # fetch mail, file, queue
    python -m gst_agent.main watch      [--interval MIN]    # ingest on a loop, forever
    python -m gst_agent.main process    [--period MMYYYY]   # export + reconcile + notify
    python -m gst_agent.main quarantine [--resolve MSG_ID]  # list / resolve unmatched mail

If --period is omitted, both commands default to the previous calendar month.
Wiring is driven entirely by ``.env`` (see ``.env.example``). With defaults
(GSP_PROVIDER=mock, no ANTHROPIC_API_KEY) it runs fully offline for development.
"""

from __future__ import annotations

import argparse
import logging
import re
from datetime import date, timedelta
from pathlib import Path

from .config import get_settings
from .db import Database
from .notify import NullNotifier
from .orchestrator import Orchestrator
from .review.ai_review import AiReviewer
from .tally.client import TallyClient
from .tally.exports import HttpTallyExporter


def _current_period() -> str:
    """Return MMYYYY for the previous calendar month.

    Example: if today is 2026-07-03, returns '062026'.
    """
    today = date.today()
    last_month = today.replace(day=1) - timedelta(days=1)
    return last_month.strftime("%m%Y")


def _sync_csv(db: Database) -> None:
    """Read clients.csv and sender_map.csv from the project root and sync to DB."""
    from .ingestion.csv_loader import sync_clients, sync_sender_map

    root = Path(__file__).parent.parent
    n_clients = sync_clients(db, root / "clients.csv")
    n_senders = sync_sender_map(db, root / "sender_map.csv")
    if n_clients or n_senders:
        print(f"CSV sync: {n_clients} client(s), {n_senders} sender mapping(s).")


def build_orchestrator(db: Database) -> Orchestrator:
    s = get_settings()

    from .ingestion.email_gmail import GmailMailSource
    from .tally.backup import BackupManager
    from .tally.importer import TallyImporter

    mail = GmailMailSource(str(s.gmail_credentials_path), str(s.gmail_token_path))
    tally_client = TallyClient(s.tally_url)
    tally = HttpTallyExporter(tally_client)
    # No GSP is wired here — Option A never touches the GST portal.
    # For Option B (API route) see gst/provider_gstzen.py and gst/provider.get_provider.
    anthropic_key = s.anthropic_api_key.get_secret_value()
    reviewer = AiReviewer(
        anthropic_key,
        classify_model=s.ai_classify_model,
        review_model=s.ai_review_model,
    ) if anthropic_key else None
    notifier = _build_notifier(s)
    backup_mgr = BackupManager(str(s.backup_root))
    importer = TallyImporter(tally_client, tally, backup_mgr)

    return Orchestrator(
        db, str(s.files_root), mail, tally,
        tally_importer=importer,
        reviewer=reviewer, notifier=notifier,
        match_threshold=s.client_match_confidence_threshold,
    )


def _build_notifier(s):
    if s.notify_channel == "email" and s.smtp_host and s.notify_to:
        from .notify.email import EmailNotifier

        return EmailNotifier(
            s.smtp_host, s.smtp_port, s.smtp_user,
            s.smtp_password.get_secret_value(),
            s.smtp_from, s.notify_to,
        )
    if s.notify_channel == "whatsapp" and s.whatsapp_phone_id and s.notify_to:
        from .notify.whatsapp import WhatsAppNotifier

        return WhatsAppNotifier(
            s.whatsapp_phone_id, s.whatsapp_token.get_secret_value(), s.notify_to
        )
    return NullNotifier()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    s = get_settings()

    parser = argparse.ArgumentParser(prog="gst_agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="fetch mail, file attachments, queue jobs")
    p_ingest.add_argument(
        "--period", default=None,
        help="MMYYYY, e.g. 062026 (default: previous month)",
    )

    p_proc = sub.add_parser("process", help="export from Tally, reconcile, save file, notify CA")
    p_proc.add_argument(
        "--period", default=None,
        help="MMYYYY, e.g. 062026 (default: previous month)",
    )
    p_proc.add_argument("--client", help="process a single client code only")

    p_watch = sub.add_parser(
        "watch", help="run ingest repeatedly, polling Gmail for new mail"
    )
    p_watch.add_argument(
        "--period", default=None,
        help="MMYYYY, e.g. 062026 (default: previous month, re-evaluated each cycle)",
    )
    p_watch.add_argument(
        "--interval", type=int, default=15, metavar="MIN",
        help="minutes between polls (default: 15)",
    )

    p_quar = sub.add_parser(
        "quarantine", help="list unmatched emails, or mark one resolved"
    )
    p_quar.add_argument(
        "--resolve", metavar="MESSAGE_ID",
        help="mark this quarantined email as resolved (after fixing sender_map.csv)",
    )

    args = parser.parse_args()

    db = Database(s.db_path)
    _sync_csv(db)

    if args.command == "quarantine":
        _run_quarantine(db, args.resolve)
        return

    period = args.period or _current_period()
    if not re.match(r"^(0[1-9]|1[0-2])\d{4}$", period):
        parser.error(f"invalid --period {period!r}: want MMYYYY, e.g. 062026")

    if args.command == "watch":
        _run_watch(db, s, args.period, args.interval)

    elif args.command == "ingest":
        orch = build_orchestrator(db)
        jobs = orch.ingest(period, query=s.gmail_query)
        print(f"Ingested {len(jobs)} job(s) for period {period}; "
              f"{len(db.list_quarantine())} email(s) quarantined.")

    elif args.command == "process":
        orch = build_orchestrator(db)
        codes = [args.client] if args.client else [c.code for c in db.list_clients()]
        processed = 0
        for code in codes:
            job = db.get_job(f"{code}:{period}")
            if job is None:
                if args.client:
                    print(f"{code}:{period}: no job found — run ingest first?")
                continue
            result = orch.process_job(job.id)
            processed += 1
            print(f"{result.id}: {result.status.value} "
                  f"({len(result.issues)} issue(s))")
        if not args.client and processed == 0:
            print(f"No jobs found for period {period} — run ingest first?")


def _client_filter_query(db: Database, base: str) -> str | None:
    """Build a Gmail query restricted to the master sheet (clients.csv).

    Only mail that could be monthly GST data gets fetched at all:
      - sender is one of the client emails from clients.csv / sender_map,
      - it has attachments,
      - the subject mentions GST (clients are told to use
        "GST <Company Name> <Month Year>" — see client_matcher.py).

    The exact client is then resolved by ClientMatcher as usual. Returns None
    when the master sheet has no email addresses yet (nothing safe to fetch).
    """
    senders: set[str] = {a.lower() for a in db.list_senders()}
    for c in db.list_clients():
        senders.update(a.strip().lower() for a in c.email_addresses if a.strip())
    if not senders:
        return None
    froms = " OR ".join(sorted(senders))
    parts = [base.strip(), "has:attachment", "subject:GST", f"from:({froms})"]
    return " ".join(p for p in parts if p)


def _run_watch(db: Database, s, fixed_period: str | None, interval_min: int) -> None:
    """Poll Gmail on a loop: ingest every ``interval_min`` minutes until Ctrl-C.

    Each cycle re-reads clients.csv / sender_map.csv (so the CA can add a new
    client without restarting) and fetches only mail matching the master-sheet
    filter from :func:`_client_filter_query`.

    Re-ingesting is safe: jobs are keyed by client:period (existing jobs are
    updated in place) and quarantine entries are deduplicated by message id,
    so each cycle only adds what is genuinely new.
    """
    import time

    if interval_min < 1:
        raise SystemExit("--interval must be at least 1 minute")
    orch = build_orchestrator(db)
    print(f"Watching Gmail every {interval_min} min for client mail "
          "(from master-sheet senders, has:attachment, subject:GST). "
          "Press Ctrl-C to stop.")
    while True:
        period = fixed_period or _current_period()
        try:
            _sync_csv(db)  # pick up clients the CA added since last cycle
            query = _client_filter_query(db, s.gmail_query)
            if query is None:
                print("clients.csv has no client email addresses yet — "
                      "nothing to watch for; will re-check next cycle.")
            else:
                jobs = orch.ingest(period, query=query)
                print(f"[{date.today().isoformat()}] period {period}: "
                      f"{len(jobs)} job(s) touched, "
                      f"{len(db.list_quarantine())} email(s) in quarantine.")
        except Exception:
            logging.getLogger(__name__).exception("watch cycle failed; will retry")
        try:
            time.sleep(interval_min * 60)
        except KeyboardInterrupt:
            print("Stopped.")
            return


def _run_quarantine(db: Database, resolve_id: str | None) -> None:
    if resolve_id:
        db.resolve_quarantine(resolve_id)
        print(f"Marked {resolve_id} resolved.")
        return
    entries = db.list_quarantine()
    if not entries:
        print("Quarantine is empty.")
        return
    print(f"{len(entries)} unresolved email(s):")
    for e in entries:
        print(f"  {e['message_id']}  {e['created_at'][:10]}  "
              f"from {e['sender']!r}  subject {e['subject']!r}  ({e['reason']})")
    print("\nTo resolve: add the sender to sender_map.csv, then run\n"
          "  python -m gst_agent.main quarantine --resolve <MESSAGE_ID>")


if __name__ == "__main__":
    main()
