"""Tests for the rolling 3-month backup manager."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from gst_agent.tally.backup import BackupManager, _cutoff_ym, _period_to_ym


def test_save_writes_file(tmp_path):
    bm = BackupManager(tmp_path)
    dest = bm.save("ACME", "ACME Enterprises", "062026", "<xml/>")
    assert dest.exists()
    assert dest.read_text() == "<xml/>"


def test_save_manifest_entry(tmp_path):
    bm = BackupManager(tmp_path)
    bm.save("ACME", "ACME Enterprises", "062026", "<xml/>")
    entries = bm.list_backups()
    assert len(entries) == 1
    e = entries[0]
    assert e["client_code"] == "ACME"
    assert e["period"] == "062026"
    assert e["calendar_month"] == "2026-06"
    assert e["tally_company"] == "ACME Enterprises"


def test_save_overwrites_same_period(tmp_path):
    bm = BackupManager(tmp_path)
    bm.save("ACME", "ACME Enterprises", "062026", "<old/>")
    bm.save("ACME", "ACME Enterprises", "062026", "<new/>")
    entries = bm.list_backups()
    assert len(entries) == 1
    dest = tmp_path / "ACME" / "062026.xml"
    assert dest.read_text() == "<new/>"


def test_save_multiple_clients(tmp_path):
    bm = BackupManager(tmp_path)
    bm.save("ACME", "ACME Co", "062026", "<a/>")
    bm.save("SHARMA", "Sharma Tex", "062026", "<s/>")
    assert len(bm.list_backups()) == 2


def test_prune_removes_old_backups(tmp_path):
    bm = BackupManager(tmp_path)
    # Manually plant an old entry in the manifest with a past calendar_month.
    old_file = tmp_path / "ACME" / "012024.xml"
    old_file.parent.mkdir(parents=True)
    old_file.write_text("<old/>")
    manifest = [{
        "client_code": "ACME",
        "tally_company": "ACME Co",
        "period": "012024",
        "calendar_month": "2024-01",
        "created_at": "2024-01-15T00:00:00+00:00",
        "file_path": "ACME/012024.xml",
    }]
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))

    # Saving any new backup triggers pruning.
    bm.save("ACME", "ACME Co", "062026", "<new/>")

    entries = bm.list_backups()
    # Old entry should be gone.
    assert all(e["period"] != "012024" for e in entries)
    assert not old_file.exists()


def test_prune_keeps_recent_backups(tmp_path):
    bm = BackupManager(tmp_path)
    # Save a backup for the current period — it should survive pruning.
    dest = bm.save("ACME", "ACME Co", "062026", "<data/>")
    # Save another backup which again triggers pruning.
    bm.save("SHARMA", "Sharma Tex", "062026", "<s/>")
    assert dest.exists()
    assert len(bm.list_backups()) == 2


def test_period_to_ym():
    assert _period_to_ym("062026") == "2026-06"
    assert _period_to_ym("012025") == "2025-01"
    assert _period_to_ym("122024") == "2024-12"


def test_cutoff_ym_format():
    cutoff = _cutoff_ym()
    # Should be YYYY-MM format.
    parts = cutoff.split("-")
    assert len(parts) == 2
    assert len(parts[0]) == 4
    assert len(parts[1]) == 2


def test_missing_manifest_returns_empty(tmp_path):
    bm = BackupManager(tmp_path)
    assert bm.list_backups() == []


def test_corrupted_manifest_returns_empty(tmp_path):
    bm = BackupManager(tmp_path)
    (tmp_path / "manifest.json").write_text("not json")
    assert bm.list_backups() == []
