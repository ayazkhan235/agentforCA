"""Rolling 3-calendar-month backup of TallyPrime company data.

Before importing new data into a client's real Tally company, the system exports
the company's current data as XML and saves it here. On every run, backups from
periods earlier than 3 calendar months ago are automatically deleted.

Folder layout::

    <backup_root>/
        manifest.json
        SHARMA_TEX/
            062026.xml
            052026.xml
        ACME/
            062026.xml
            ...

manifest.json tracks: client_code, tally_company, period, calendar_month,
created_at, file_path.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("gst_agent.backup")

_MANIFEST_FILE = "manifest.json"


class BackupManager:
    def __init__(self, backup_root: str | Path) -> None:
        self.root = Path(backup_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._manifest_path = self.root / _MANIFEST_FILE

    # --- Public API -------------------------------------------------------

    def save(
        self,
        client_code: str,
        tally_company: str,
        period: str,
        xml_data: str,
    ) -> Path:
        """Write *xml_data* as a backup for *client_code* / *period*.

        Returns the path of the written file.
        Automatically prunes backups older than 3 calendar months.
        """
        self._prune_old_backups()

        folder = self.root / client_code
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{period}.xml"
        dest.write_text(xml_data, encoding="utf-8")

        entry = {
            "client_code": client_code,
            "tally_company": tally_company,
            "period": period,
            "calendar_month": _period_to_ym(period),
            "created_at": _now(),
            "file_path": str(dest.relative_to(self.root)),
        }
        manifest = self._load_manifest()
        # Replace any existing entry for same client+period.
        manifest = [
            e for e in manifest
            if not (e["client_code"] == client_code and e["period"] == period)
        ]
        manifest.append(entry)
        self._save_manifest(manifest)

        log.info("backup saved: %s", dest)
        return dest

    def list_backups(self) -> list[dict]:
        return self._load_manifest()

    # --- Internal ---------------------------------------------------------

    def _prune_old_backups(self) -> None:
        cutoff = _cutoff_ym()
        manifest = self._load_manifest()
        kept, pruned = [], 0
        for entry in manifest:
            if entry.get("calendar_month", "9999-99") < cutoff:
                path = self.root / entry["file_path"]
                try:
                    path.unlink(missing_ok=True)
                    log.info("pruned old backup: %s", path)
                except OSError as exc:
                    log.warning("could not delete backup %s: %s", path, exc)
                pruned += 1
            else:
                kept.append(entry)
        if pruned:
            self._save_manifest(kept)
            log.info("pruned %d backup(s) older than %s", pruned, cutoff)

    def _load_manifest(self) -> list[dict]:
        if not self._manifest_path.exists():
            return []
        try:
            return json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []

    def _save_manifest(self, entries: list[dict]) -> None:
        self._manifest_path.write_text(
            json.dumps(entries, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )


# --- helpers --------------------------------------------------------------

def _period_to_ym(period: str) -> str:
    """Convert MMYYYY → 'YYYY-MM' for chronological string comparison."""
    mm = period[:2]
    yyyy = period[2:]
    return f"{yyyy}-{mm}"


def _cutoff_ym() -> str:
    """Return the 'YYYY-MM' string for 3 calendar months ago.

    Backups with calendar_month < cutoff are pruned.
    Example: if today is July 2026, cutoff = '2026-04'.
             Keeps Jun, May, Apr; deletes Mar and earlier.
    """
    now = datetime.now(timezone.utc)
    month = now.month - 3
    year = now.year
    while month <= 0:
        month += 12
        year -= 1
    return f"{year}-{month:02d}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
