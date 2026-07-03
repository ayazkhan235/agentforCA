"""Tests for the GSTR-1 JSON parser."""

import json
from decimal import Decimal
from pathlib import Path

from gst_agent.ingestion.gstr1_json_parser import parse_gstr1_json


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_parse_b2b_single_item(tmp_path):
    f = tmp_path / "g.json"
    _write(f, {
        "gstin": "27ABCDE1234F1Z5",
        "fp": "062026",
        "b2b": [
            {
                "ctin": "27XYZAB5678G1Z2",
                "inv": [
                    {
                        "inum": "INV-001",
                        "idt": "01-06-2026",
                        "val": 11800,
                        "itms": [{"num": 1, "itm_det": {"txval": 10000, "rt": 18, "iamt": 1800, "camt": 0, "samt": 0}}],
                    }
                ],
            }
        ],
    })
    invoices = parse_gstr1_json(f)
    assert len(invoices) == 1
    inv = invoices[0]
    assert inv.invoice_no == "INV-001"
    assert inv.counterparty_gstin == "27XYZAB5678G1Z2"
    assert inv.taxable_value == Decimal("10000")
    assert inv.igst == Decimal("1800")
    assert inv.supply_type == "b2b"


def test_parse_b2cs_item(tmp_path):
    f = tmp_path / "g.json"
    _write(f, {"b2cs": [{"pos": "27", "rt": 18, "txval": 5000, "iamt": 900, "camt": 0, "samt": 0}]})
    invoices = parse_gstr1_json(f)
    assert len(invoices) == 1
    assert invoices[0].supply_type == "b2c"
    assert invoices[0].taxable_value == Decimal("5000")


def test_parse_flat_invoices_format(tmp_path):
    f = tmp_path / "g.json"
    _write(f, {
        "invoices": [
            {"invoice_no": "INV-X", "gstin": "27ABCDE1234F1Z5",
             "taxable_value": 2000, "igst": 360, "cgst": 0, "sgst": 0, "supply_type": "B2B"},
        ]
    })
    invoices = parse_gstr1_json(f)
    assert len(invoices) == 1
    assert invoices[0].invoice_no == "INV-X"
    assert invoices[0].igst == Decimal("360")


def test_parse_empty_file(tmp_path):
    f = tmp_path / "g.json"
    _write(f, {"fp": "062026"})
    assert parse_gstr1_json(f) == []
