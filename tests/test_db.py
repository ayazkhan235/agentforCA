from gst_agent.db import Database
from gst_agent.models import Client, Job, JobStatus


def test_client_roundtrip():
    db = Database(":memory:")
    db.upsert_client(Client(code="ABC", name="ABC Pvt Ltd", gstin="27ABCDE1234F1Z5"))
    got = db.get_client("ABC")
    assert got is not None and got.name == "ABC Pvt Ltd"
    assert [c.code for c in db.list_clients()] == ["ABC"]


def test_job_save_and_status_filter():
    db = Database(":memory:")
    job = Job(id="ABC:062026", client_code="ABC", period="062026")
    db.save_job(job)
    job.status = JobStatus.DONE
    db.save_job(job)
    assert db.get_job("ABC:062026").status is JobStatus.DONE
    assert len(db.list_jobs(status="done")) == 1
    assert db.list_jobs(status="filed") == []


def test_sender_learning():
    db = Database(":memory:")
    assert db.lookup_sender("x@y.com") is None
    db.remember_sender("X@Y.com", "ABC")
    assert db.lookup_sender("x@y.com") == "ABC"  # case-insensitive


def test_quarantine_flow():
    db = Database(":memory:")
    is_new = db.quarantine_email("m1", "s@x.com", "subj", "no match", "{}")
    assert is_new is True
    assert len(db.list_quarantine()) == 1
    # Duplicate insert returns False (ON CONFLICT DO NOTHING).
    assert db.quarantine_email("m1", "s@x.com", "subj", "no match", "{}") is False
    db.resolve_quarantine("m1")
    assert db.list_quarantine() == []
    assert len(db.list_quarantine(include_resolved=True)) == 1
