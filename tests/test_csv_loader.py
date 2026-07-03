"""Tests for CSV-based client and sender-map loading."""

import csv
from pathlib import Path

from gst_agent.db import Database
from gst_agent.ingestion.csv_loader import sync_clients, sync_sender_map


def _write_clients(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["code", "name", "gstin", "email", "keywords", "tally_company"]
        )
        writer.writeheader()
        writer.writerows(rows)


def _write_sender_map(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["sender", "client_code"])
        writer.writeheader()
        writer.writerows(rows)


def test_sync_clients_upserts_into_db(tmp_path):
    csv_path = tmp_path / "clients.csv"
    _write_clients(csv_path, [
        {"code": "ABC", "name": "ABC Ltd", "gstin": "27ABCDE1234F1Z5",
         "email": "a@abc.com", "keywords": "abc gst", "tally_company": "ABC Ltd"},
    ])
    db = Database(":memory:")
    count = sync_clients(db, csv_path)
    assert count == 1
    client = db.get_client("ABC")
    assert client is not None
    assert client.name == "ABC Ltd"
    assert "a@abc.com" in client.email_addresses
    assert "abc gst" in client.subject_keywords
    assert client.tally_company == "ABC Ltd"


def test_sync_clients_multiple_emails(tmp_path):
    csv_path = tmp_path / "clients.csv"
    _write_clients(csv_path, [
        {"code": "X", "name": "X Co", "gstin": "27XYZAB5678G1Z2",
         "email": "a@x.com;b@x.com", "keywords": "", "tally_company": ""},
    ])
    db = Database(":memory:")
    sync_clients(db, csv_path)
    client = db.get_client("X")
    assert "a@x.com" in client.email_addresses
    assert "b@x.com" in client.email_addresses


def test_sync_clients_is_idempotent(tmp_path):
    csv_path = tmp_path / "clients.csv"
    _write_clients(csv_path, [
        {"code": "ABC", "name": "ABC Ltd", "gstin": "27ABCDE1234F1Z5",
         "email": "a@abc.com", "keywords": "", "tally_company": ""},
    ])
    db = Database(":memory:")
    sync_clients(db, csv_path)
    sync_clients(db, csv_path)
    assert len(db.list_clients()) == 1


def test_sync_sender_map(tmp_path):
    csv_path = tmp_path / "sender_map.csv"
    _write_sender_map(csv_path, [
        {"sender": "priya@gmail.com", "client_code": "ABC"},
    ])
    db = Database(":memory:")
    count = sync_sender_map(db, csv_path)
    assert count == 1
    assert db.lookup_sender("priya@gmail.com") == "ABC"


def test_missing_files_are_silently_skipped(tmp_path):
    db = Database(":memory:")
    assert sync_clients(db, tmp_path / "clients.csv") == 0
    assert sync_sender_map(db, tmp_path / "sender_map.csv") == 0
