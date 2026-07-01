"""Seed one demo client so `ingest`/`dashboard` have something to work with.

    python scripts/seed_demo_client.py
"""

from __future__ import annotations

from gst_agent.config import get_settings
from gst_agent.db import Database
from gst_agent.models import Client


def main() -> None:
    s = get_settings()
    db = Database(s.db_path)
    db.upsert_client(
        Client(
            code="ABC",
            name="ABC Pvt Ltd",
            gstin="27ABCDE1234F1Z5",
            email_addresses=["accounts@abc.co.in"],
            subject_keywords=["ABC monthly", "ABC GST"],
            tally_company="ABC Pvt Ltd",
        )
    )
    print(f"Seeded client ABC into {s.db_path}")


if __name__ == "__main__":
    main()
