"""Detect the format of a client-supplied attachment.

Priority when multiple files exist in a folder (most authoritative first):
  1. gstr1_json  — GSTR-1 JSON exported from Tally / portal; read directly
  2. tally_xml   — Tally voucher XML export; import via staging company
  3. excel       — Standard CA template .xlsx; parse fixed columns
  4. unknown     — PDF, legacy .xls, or anything else; notify CA to handle manually

Legacy .xls is deliberately unknown: openpyxl cannot read it, so routing it to
the Excel parser would fail the job with an obscure error. The CA is asked to
have the client re-save as .xlsx instead.

Detection is by file extension first, then a quick content sniff for JSON/XML.
"""

from __future__ import annotations

import json
from pathlib import Path

# Format constants used throughout the pipeline.
FORMAT_GSTR1_JSON = "gstr1_json"
FORMAT_TALLY_XML  = "tally_xml"
FORMAT_EXCEL      = "excel"
FORMAT_UNKNOWN    = "unknown"

# Ordered by priority — first match wins when picking from multiple files.
FORMAT_PRIORITY = [FORMAT_GSTR1_JSON, FORMAT_TALLY_XML, FORMAT_EXCEL, FORMAT_UNKNOWN]


def detect_format(path: Path) -> str:
    """Return the format constant for the file at *path*."""
    suffix = path.suffix.lower()

    if suffix == ".xlsx":
        return FORMAT_EXCEL

    if suffix == ".xml":
        return FORMAT_TALLY_XML

    if suffix == ".json":
        # Sniff the JSON to distinguish a GSTR-1 export from something random.
        try:
            with path.open(encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and (
                "b2b" in data or "invoices" in data or "fp" in data
            ):
                return FORMAT_GSTR1_JSON
        except Exception:
            pass
        return FORMAT_UNKNOWN

    return FORMAT_UNKNOWN


def pick_best_file(folder: Path) -> tuple[Path, str] | None:
    """Return (path, format) for the highest-priority processable file in *folder*.

    Skips the system-generated output file (GSTR1_*.json) and the _unknown/ subdir.
    Returns None if nothing processable is found.
    """
    candidates: list[tuple[Path, str]] = []
    for p in folder.iterdir():
        if not p.is_file():
            continue
        # Skip our own output files: the portal JSON (GSTR1_<period>.json)
        # and the TaxPower import Excel (<CODE>_GSTR1_<period>.xlsx).
        if p.name.startswith("GSTR1_") and p.suffix == ".json":
            continue
        if "_GSTR1_" in p.name and p.suffix == ".xlsx":
            continue
        fmt = detect_format(p)
        if fmt != FORMAT_UNKNOWN:
            candidates.append((p, fmt))

    if not candidates:
        return None

    # Sort by format priority (lower index = higher priority).
    candidates.sort(key=lambda t: FORMAT_PRIORITY.index(t[1]))
    return candidates[0]
