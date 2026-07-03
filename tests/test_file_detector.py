"""Tests for file format detection and best-file picking."""

import json
from pathlib import Path

from gst_agent.ingestion.file_detector import (
    FORMAT_EXCEL,
    FORMAT_GSTR1_JSON,
    FORMAT_TALLY_XML,
    FORMAT_UNKNOWN,
    detect_format,
    pick_best_file,
)


def test_detect_excel(tmp_path):
    f = tmp_path / "Sales.xlsx"
    f.write_bytes(b"fake")
    assert detect_format(f) == FORMAT_EXCEL


def test_detect_tally_xml(tmp_path):
    f = tmp_path / "export.xml"
    f.write_text("<ENVELOPE/>")
    assert detect_format(f) == FORMAT_TALLY_XML


def test_detect_gstr1_json(tmp_path):
    f = tmp_path / "gstr1.json"
    f.write_text(json.dumps({"fp": "062026", "b2b": []}))
    assert detect_format(f) == FORMAT_GSTR1_JSON


def test_detect_unknown_json(tmp_path):
    f = tmp_path / "random.json"
    f.write_text(json.dumps({"foo": "bar"}))
    assert detect_format(f) == FORMAT_UNKNOWN


def test_detect_pdf_is_unknown(tmp_path):
    f = tmp_path / "invoice.pdf"
    f.write_bytes(b"%PDF")
    assert detect_format(f) == FORMAT_UNKNOWN


def test_pick_best_prefers_json_over_excel(tmp_path):
    (tmp_path / "data.xlsx").write_bytes(b"fake")
    (tmp_path / "gstr1.json").write_text(json.dumps({"b2b": []}))
    result = pick_best_file(tmp_path)
    assert result is not None
    _, fmt = result
    assert fmt == FORMAT_GSTR1_JSON


def test_pick_best_prefers_xml_over_excel(tmp_path):
    (tmp_path / "data.xlsx").write_bytes(b"fake")
    (tmp_path / "export.xml").write_text("<ENVELOPE/>")
    result = pick_best_file(tmp_path)
    assert result is not None
    _, fmt = result
    assert fmt == FORMAT_TALLY_XML


def test_pick_best_skips_output_file(tmp_path):
    (tmp_path / "GSTR1_062026.json").write_text(json.dumps({"b2b": []}))
    result = pick_best_file(tmp_path)
    assert result is None


def test_pick_best_empty_folder(tmp_path):
    assert pick_best_file(tmp_path) is None


def test_pick_best_file_skips_taxpower_excel_output(tmp_path):
    """Re-running a period must not re-ingest the system's own TaxPower Excel."""
    (tmp_path / "ABC_GSTR1_062026.xlsx").write_bytes(b"PK\x03\x04fake")
    assert pick_best_file(tmp_path) is None
