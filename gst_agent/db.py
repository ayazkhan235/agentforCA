"""SQLite persistence: clients, jobs, learned sender→client mappings, and the
quarantine queue for emails that couldn't be matched confidently.

Everything is stored in one small SQLite file (see ``Settings.db_path``). The store
is deliberately thin — it persists pydantic models as JSON so the schema stays stable
as the models evolve.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Client, Job

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    code TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    client_code TEXT NOT NULL,
    period TEXT NOT NULL,
    status TEXT NOT NULL,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sender_map (
    sender TEXT PRIMARY KEY,
    client_code TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quarantine (
    message_id TEXT PRIMARY KEY,
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    reason TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thin SQLite wrapper. Pass ``":memory:"`` for tests."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # --- Clients ---------------------------------------------------------
    def upsert_client(self, client: Client) -> None:
        self._conn.execute(
            "INSERT INTO clients(code, data) VALUES(?, ?) "
            "ON CONFLICT(code) DO UPDATE SET data=excluded.data",
            (client.code, client.model_dump_json()),
        )
        self._conn.commit()

    def get_client(self, code: str) -> Client | None:
        row = self._conn.execute(
            "SELECT data FROM clients WHERE code=?", (code,)
        ).fetchone()
        return Client.model_validate_json(row["data"]) if row else None

    def list_clients(self) -> list[Client]:
        rows = self._conn.execute("SELECT data FROM clients ORDER BY code").fetchall()
        return [Client.model_validate_json(r["data"]) for r in rows]

    # --- Jobs ------------------------------------------------------------
    def save_job(self, job: Job) -> None:
        job.updated_at = datetime.now(timezone.utc)
        self._conn.execute(
            "INSERT INTO jobs(id, client_code, period, status, data, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
            "data=excluded.data, updated_at=excluded.updated_at",
            (
                job.id,
                job.client_code,
                job.period,
                job.status.value,
                job.model_dump_json(),
                job.updated_at.isoformat(),
            ),
        )
        self._conn.commit()

    def get_job(self, job_id: str) -> Job | None:
        row = self._conn.execute(
            "SELECT data FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        return Job.model_validate_json(row["data"]) if row else None

    def list_jobs(self, status: str | None = None) -> list[Job]:
        if status:
            rows = self._conn.execute(
                "SELECT data FROM jobs WHERE status=? ORDER BY updated_at DESC",
                (status,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT data FROM jobs ORDER BY updated_at DESC"
            ).fetchall()
        return [Job.model_validate_json(r["data"]) for r in rows]

    # --- Learned sender → client mapping ---------------------------------
    def remember_sender(self, sender: str, client_code: str) -> None:
        self._conn.execute(
            "INSERT INTO sender_map(sender, client_code) VALUES(?, ?) "
            "ON CONFLICT(sender) DO UPDATE SET client_code=excluded.client_code",
            (sender.lower(), client_code),
        )
        self._conn.commit()

    def list_senders(self) -> list[str]:
        rows = self._conn.execute("SELECT sender FROM sender_map").fetchall()
        return [r["sender"] for r in rows]

    def lookup_sender(self, sender: str) -> str | None:
        row = self._conn.execute(
            "SELECT client_code FROM sender_map WHERE sender=?", (sender.lower(),)
        ).fetchone()
        return row["client_code"] if row else None

    # --- Quarantine (unmatched emails) -----------------------------------
    def quarantine_email(self, message_id: str, sender: str, subject: str,
                         reason: str, payload: str) -> bool:
        """Quarantine an unmatched email. Returns True only if newly inserted."""
        cursor = self._conn.execute(
            "INSERT INTO quarantine(message_id, sender, subject, reason, data, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(message_id) DO NOTHING",
            (message_id, sender, subject, reason, payload, _now()),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def list_quarantine(self, include_resolved: bool = False) -> list[dict]:
        sql = "SELECT * FROM quarantine"
        if not include_resolved:
            sql += " WHERE resolved=0"
        sql += " ORDER BY created_at DESC"
        return [dict(r) for r in self._conn.execute(sql).fetchall()]

    def resolve_quarantine(self, message_id: str) -> None:
        self._conn.execute(
            "UPDATE quarantine SET resolved=1 WHERE message_id=?", (message_id,)
        )
        self._conn.commit()
