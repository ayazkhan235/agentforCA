from gst_agent.db import Database
from gst_agent.main import _client_filter_query
from gst_agent.models import Client


def _db_with(*clients: Client) -> Database:
    db = Database(":memory:")
    for c in clients:
        db.upsert_client(c)
    return db


def test_no_client_emails_returns_none():
    db = _db_with(Client(code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5"))
    assert _client_filter_query(db, "newer_than:35d") is None


def test_query_includes_all_master_sheet_signals():
    db = _db_with(
        Client(
            code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5",
            email_addresses=["Accounts@abc.com", "gst@abc.com"],
        )
    )
    db.remember_sender("owner@xyz.in", "ABC")
    q = _client_filter_query(db, "newer_than:35d")
    assert q.startswith("newer_than:35d ")
    assert "has:attachment" in q
    assert "subject:GST" in q
    assert "from:(accounts@abc.com OR gst@abc.com OR owner@xyz.in)" in q


def test_empty_base_query_is_omitted():
    db = _db_with(
        Client(code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5",
               email_addresses=["a@b.com"])
    )
    assert _client_filter_query(db, "") == "has:attachment subject:GST from:(a@b.com)"
