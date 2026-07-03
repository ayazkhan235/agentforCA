"""Sync clients.csv and sender_map.csv into the SQLite database.

Called at startup so the CA's Excel edits take effect immediately on the next
scheduled run — no CLI or code changes needed.

Column layout
-------------
clients.csv:
    code, name, gstin, email, keywords, tally_company

    • email     — semicolon-separated if a client has multiple sender addresses
    • keywords  — comma-separated subject keywords (can be quoted in Excel)

sender_map.csv:
    sender, client_code

    • sender      — bare email address as it appears in email headers
    • client_code — must match a code in clients.csv / the DB
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path

from ..db import Database
from ..models import Client

log = logging.getLogger("gst_agent.csv_loader")


def sync_clients(db: Database, clients_csv: Path) -> int:
    """Read clients.csv and upsert every row into the DB. Returns rows synced."""
    if not clients_csv.exists():
        log.info("clients.csv not found at %s — skipping client sync", clients_csv)
        return 0
    count = skipped = 0
    with clients_csv.open(newline="", encoding="utf-8-sig") as fh:
        for lineno, row in enumerate(csv.DictReader(fh), start=2):
            # One malformed row must never abort the whole monthly run —
            # skip it loudly and keep syncing the rest.
            try:
                row = {(k or "").strip(): (v.strip() if v else "")
                       for k, v in row.items()}
                code = row.get("code", "")
                name = row.get("name", "")
                gstin = row.get("gstin", "")
                if not (code and name and gstin):
                    raise ValueError("code, name and gstin are all required")
                emails = [e.strip() for e in row.get("email", "").split(";") if e.strip()]
                keywords = [k.strip() for k in row.get("keywords", "").split(",") if k.strip()]
                client = Client(
                    code=code,
                    name=name,
                    gstin=gstin,
                    email_addresses=emails,
                    subject_keywords=keywords,
                    tally_company=row.get("tally_company") or None,
                    file_password=row.get("file_password") or None,
                )
            except (ValueError, KeyError) as exc:
                skipped += 1
                log.error("clients.csv line %d skipped: %s", lineno, exc)
                continue
            db.upsert_client(client)
            count += 1
            log.debug("upserted client %s (%s)", client.code, client.name)
    if skipped:
        log.warning("clients.csv: %d row(s) skipped — fix and re-run", skipped)
    log.info("synced %d client(s) from clients.csv", count)
    return count


def sync_sender_map(db: Database, sender_map_csv: Path) -> int:
    """Read sender_map.csv and call db.remember_sender for each row. Returns rows synced."""
    if not sender_map_csv.exists():
        log.info("sender_map.csv not found at %s — skipping sender map sync", sender_map_csv)
        return 0
    count = 0
    with sender_map_csv.open(newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            sender = row.get("sender", "").strip()
            client_code = row.get("client_code", "").strip()
            if sender and client_code:
                db.remember_sender(sender, client_code)
                count += 1
                log.debug("mapped sender %s → %s", sender, client_code)
    log.info("synced %d sender mapping(s) from sender_map.csv", count)
    return count
