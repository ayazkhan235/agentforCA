"""Regression tests for the security/robustness hardening pass:
XML injection guards, path validation, collision-safe writes, CSV row skipping.
"""

import pytest

from gst_agent.db import Database
from gst_agent.ingestion.csv_loader import sync_clients
from gst_agent.ingestion.filing_store import FilingStore, _dedupe, _safe_name
from gst_agent.models import Attachment
from gst_agent.tally.client import TallyError, _validate_voucher_xml


# --- S1/S4: Tally voucher XML validation ---------------------------------

def test_voucher_xml_rejects_doctype():
    with pytest.raises(TallyError, match="DOCTYPE"):
        _validate_voucher_xml('<!DOCTYPE foo [<!ENTITY x "y">]><TALLYMESSAGE/>')


def test_voucher_xml_rejects_malformed():
    with pytest.raises(TallyError, match="not well-formed"):
        _validate_voucher_xml("<TALLYMESSAGE><unclosed>")


def test_voucher_xml_accepts_multi_root_fragment():
    _validate_voucher_xml("<TALLYMESSAGE><V>1</V></TALLYMESSAGE><TALLYMESSAGE/>")


# --- S3: folder_for validation --------------------------------------------

def test_folder_for_rejects_traversal_code(tmp_path):
    store = FilingStore(tmp_path)
    with pytest.raises(ValueError, match="invalid client code"):
        store.folder_for("../evil", "062026")


def test_folder_for_rejects_bad_period(tmp_path):
    store = FilingStore(tmp_path)
    with pytest.raises(ValueError, match="invalid period"):
        store.folder_for("ABC", "132026")   # month 13


def test_safe_name_strips_directories():
    assert _safe_name("../../etc/passwd") == "passwd"
    assert _safe_name("") == "attachment"


# --- R3: collision-safe, idempotent attachment writes ---------------------

def _save(store, code, content, filename="Sales.xlsx"):
    att = Attachment(filename=filename, content_type="x", size_bytes=len(content))
    return store.save_attachment(code, "062026", att, content)


def test_same_bytes_rerun_is_idempotent(tmp_path):
    store = FilingStore(tmp_path)
    a1 = _save(store, "ABC", b"same")
    a2 = _save(store, "ABC", b"same")
    assert a1.saved_path == a2.saved_path
    folder = tmp_path / "ABC" / "062026"
    assert len(list(folder.glob("Sales*.xlsx"))) == 1


def test_different_bytes_same_name_do_not_clobber(tmp_path):
    store = FilingStore(tmp_path)
    a1 = _save(store, "ABC", b"first")
    a2 = _save(store, "ABC", b"second")
    assert a1.saved_path != a2.saved_path
    folder = tmp_path / "ABC" / "062026"
    files = sorted(f.name for f in folder.glob("Sales*.xlsx"))
    assert files == ["Sales.xlsx", "Sales_2.xlsx"]


# --- R2: malformed clients.csv rows skipped, not fatal --------------------

def test_bad_csv_row_skipped_good_rows_synced(tmp_path):
    csv_file = tmp_path / "clients.csv"
    csv_file.write_text(
        "code,name,gstin,email,keywords,tally_company\n"
        "ABC,ABC Pvt Ltd,27ABCDE1234F1Z5,a@abc.in,,ABC Pvt Ltd\n"
        ",Missing Code,27ABCDE1234F1Z5,,,\n"          # bad: no code
        "XYZ,XYZ Ltd,29XYZDE1234F1Z5,x@xyz.in,,XYZ Ltd\n",
        encoding="utf-8",
    )
    db = Database(":memory:")
    assert sync_clients(db, csv_file) == 2
    assert {c.code for c in db.list_clients()} == {"ABC", "XYZ"}
