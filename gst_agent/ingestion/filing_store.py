"""Client-wise folder layout and attachment kind detection.

Layout::

    <files_root>/<CLIENT_CODE>/<PERIOD>/
        Sales.xlsx
        Purchase.xlsx
        Bank.pdf
        _unknown/<original name>   # anything we couldn't type confidently

Attachment "kind" is guessed from the filename with simple, auditable patterns.
Anything ambiguous is kept but marked ``unknown`` and dropped in ``_unknown/`` — the
same quarantine philosophy as client matching: keep it, flag it, never mis-file it.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..models import Attachment

_KIND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("sales", re.compile(r"sale|gstr[-_ ]?1|outward|b2b", re.I)),
    ("purchase", re.compile(r"purchase|inward|gstr[-_ ]?2|itc", re.I)),
    ("bank", re.compile(r"bank|statement|passbook", re.I)),
    ("instructions", re.compile(r"instruction|note|readme|cover", re.I)),
]


def detect_kind(filename: str) -> str:
    for kind, pattern in _KIND_PATTERNS:
        if pattern.search(filename):
            return kind
    return "unknown"


class FilingStore:
    def __init__(self, files_root: str | Path) -> None:
        self.root = Path(files_root)

    def folder_for(self, client_code: str, period: str) -> Path:
        return self.root / client_code / period

    def save_attachment(
        self, client_code: str, period: str, attachment: Attachment, content: bytes
    ) -> Attachment:
        """Write ``content`` to the client's folder and return an updated Attachment."""
        kind = detect_kind(attachment.filename)
        base = self.folder_for(client_code, period)
        target_dir = base if kind != "unknown" else base / "_unknown"
        target_dir.mkdir(parents=True, exist_ok=True)

        dest = target_dir / _safe_name(attachment.filename)
        dest.write_bytes(content)

        return attachment.model_copy(
            update={
                "kind": kind,
                "saved_path": str(dest),
                "size_bytes": len(content),
            }
        )

    def save_return_file(self, client_code: str, period: str, draft) -> Path:
        """Serialise a ReturnDraft to JSON and write it to the client's period folder.

        Returns the absolute Path of the written file, e.g.:
            <files_root>/SHARMA_TEX/062026/GSTR1_062026.json
        """
        folder = self.folder_for(client_code, period)
        folder.mkdir(parents=True, exist_ok=True)
        filename = f"{draft.return_type}_{period}.json"
        path = folder / filename
        path.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
        return path


def _safe_name(name: str) -> str:
    """Prevent path traversal / odd characters in an attachment filename."""
    name = Path(name).name  # strip any directory component
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    return name or "attachment"
