"""Client-wise folder layout and attachment kind detection.

Layout::

    <files_root>/<CLIENT_CODE>/<PERIOD>/
        Sales.xlsx
        Purchase.xlsx
        Bank.pdf
        _unknown/<original name>   # anything we couldn't type confidently

Attachment "kind" is guessed from the filename with simple, auditable patterns.
If the filename gives no signal, we peek at the file content (Excel headers / PDF
text) for a second chance. Anything still ambiguous is kept but marked ``unknown``
and dropped in ``_unknown/`` — the same quarantine philosophy as client matching:
keep it, flag it, never mis-file it.

Password-protected .xlsx files (ported from branch claude/gsp-gstn-definitions-b7ltep):
  Option 1 — protected + no usable password → saved to _unknown/, CA notified.
  Option 3 — the client's pre-registered password (Client.file_password) is tried
             first; on success the DECRYPTED bytes are filed so downstream
             parsing (excel_parser) just works. Decryption uses msoffcrypto-tool.

Legacy .xls files are NOT supported (openpyxl cannot read them, and their CFBF
container is indistinguishable from an encrypted .xlsx by magic bytes alone).
They are filed by filename signal only and the pipeline later asks the CA to
have the client re-send as .xlsx.
"""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path

from ..models import Attachment

log = logging.getLogger("gst_agent.filing_store")

# Attachments larger than this skip the content-peek (openpyxl/pypdf could OOM
# on a decompression bomb) and are filed by filename signal only.
MAX_PEEK_BYTES = 30 * 1024 * 1024

_CODE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_PERIOD_RE = re.compile(r"^(0[1-9]|1[0-2])\d{4}$")   # MMYYYY, month 01-12

_KIND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("sales", re.compile(r"sale|gstr[-_ ]?1|outward|b2b|customer|client", re.I)),
    ("purchase", re.compile(r"purchase|inward|gstr[-_ ]?2|itc|supplier|vendor", re.I)),
    ("bank", re.compile(r"bank|statement|passbook|debit|credit|balance", re.I)),
    ("instructions", re.compile(r"instruction|note|readme|cover|remark", re.I)),
    ("notice", re.compile(r"notice|demand|scn|show.cause|intimation", re.I)),
]


def detect_kind(filename: str) -> str:
    """Detect file type from filename patterns."""
    for kind, pattern in _KIND_PATTERNS:
        if pattern.search(filename):
            return kind
    return "unknown"


def detect_kind_from_content(filename: str, content: bytes) -> str:
    """Peek inside the file when filename gives no signal.

    Excel (.xlsx): reads first-row headers and matches against known patterns.
    PDF:           extracts first 1000 chars of text and matches against patterns.

    ``content`` must already be plaintext — encrypted .xlsx is handled (decrypted
    or diverted to _unknown/) by :meth:`FilingStore.save_attachment` before this
    is called. Legacy .xls is skipped: openpyxl cannot read it.
    """
    ext = Path(filename).suffix.lower()

    if ext == ".xlsx":
        return _peek_excel(content)

    if ext == ".pdf":
        return _peek_pdf(content)

    return "unknown"


def is_excel_protected(content: bytes) -> bool:
    """Return True if an .xlsx file is password protected.

    Only meaningful for .xlsx: a plain .xlsx is a zip archive ("PK..."), while an
    encrypted one is wrapped in a CFBF container. Do NOT call this for legacy
    .xls — those are CFBF even when unprotected.
    """
    return content[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def decrypt_excel(content: bytes, password: str) -> bytes | None:
    """Decrypt an encrypted .xlsx with *password*; return plaintext bytes or None.

    Returns None (never raises) if the password is wrong, the file is not a
    valid encrypted Office file, or msoffcrypto-tool is not installed.
    """
    try:
        import msoffcrypto
    except ImportError:
        log.warning(
            "msoffcrypto-tool is not installed — cannot decrypt protected files "
            "(pip install msoffcrypto-tool)"
        )
        return None
    try:
        office = msoffcrypto.OfficeFile(io.BytesIO(content))
        office.load_key(password=password)
        out = io.BytesIO()
        office.decrypt(out)
        return out.getvalue()
    except Exception as exc:  # noqa: BLE001 - wrong password / corrupt file
        log.warning("decryption with registered password failed: %s", exc)
        return None


def _peek_excel(content: bytes) -> str:
    """Read first-row headers from an .xlsx file and classify."""
    try:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        first_row = " ".join(
            str(cell.value or "") for cell in next(ws.iter_rows(max_row=1))
        )
        wb.close()
        log.debug("Excel content peek: %r", first_row[:120])
        for kind, pattern in _KIND_PATTERNS:
            if pattern.search(first_row):
                return kind
    except Exception as exc:  # noqa: BLE001
        log.debug("Excel peek failed: %s", exc)
    return "unknown"


def _peek_pdf(content: bytes) -> str:
    """Extract text from first page of PDF and classify."""
    try:
        import pypdf  # optional dep — skip gracefully if absent
        reader = pypdf.PdfReader(io.BytesIO(content))
        text = reader.pages[0].extract_text() or "" if reader.pages else ""
        text = text[:1000]
        log.debug("PDF content peek: %r", text[:120])
        for kind, pattern in _KIND_PATTERNS:
            if pattern.search(text):
                return kind
    except Exception as exc:  # noqa: BLE001
        log.debug("PDF peek failed (pypdf missing or unreadable): %s", exc)
    return "unknown"


class FilingStore:
    def __init__(self, files_root: str | Path) -> None:
        self.root = Path(files_root)

    def folder_for(self, client_code: str, period: str) -> Path:
        """Client period folder. Both components are validated so a bad value in
        clients.csv (or a CLI typo) can never escape files_root or create junk."""
        if not _CODE_RE.match(client_code):
            raise ValueError(f"invalid client code {client_code!r}")
        if not _PERIOD_RE.match(period):
            raise ValueError(f"invalid period {period!r} (want MMYYYY)")
        return self.root / client_code / period

    def save_attachment(
        self,
        client_code: str,
        period: str,
        attachment: Attachment,
        content: bytes,
        file_password: str | None = None,
    ) -> Attachment:
        """Write ``content`` to the client's folder and return an updated Attachment.

        ``file_password`` is the client's pre-registered password (Option 3).
        A protected .xlsx that the password unlocks is saved DECRYPTED so the
        parser can read it later. If the file is protected and no password
        works, it lands in _unknown/ and is_protected=True is set on the
        returned Attachment (Option 1).
        """
        ext = Path(attachment.filename).suffix.lower()
        is_protected = False

        # Encrypted .xlsx is handled up front, regardless of filename signal:
        # even a correctly-named protected file is useless to the parser unless
        # it is decrypted here.
        if ext == ".xlsx" and is_excel_protected(content):
            decrypted = decrypt_excel(content, file_password) if file_password else None
            if decrypted is not None:
                log.info("decrypted %r with the client's registered password",
                         attachment.filename)
                content = decrypted
            else:
                is_protected = True
                log.warning(
                    "PROTECTED FILE: %r for client %s — saved to _unknown, CA notified",
                    attachment.filename, client_code,
                )

        kind = "unknown" if is_protected else detect_kind(attachment.filename)

        # Filename gave no signal — peek inside the file for a second chance
        # (skipped for oversized files: decompression bombs could OOM the run).
        if kind == "unknown" and not is_protected:
            if len(content) > MAX_PEEK_BYTES:
                log.warning("attachment %r is %d bytes — too large for content peek",
                            attachment.filename, len(content))
            else:
                peeked = detect_kind_from_content(attachment.filename, content)
                if peeked != "unknown":
                    log.info("content peek resolved %r → %s", attachment.filename, peeked)
                    kind = peeked

        base = self.folder_for(client_code, period)
        target_dir = base if kind != "unknown" else base / "_unknown"
        target_dir.mkdir(parents=True, exist_ok=True)

        dest = target_dir / _safe_name(attachment.filename)
        dest = _dedupe(dest, content)
        dest.write_bytes(content)

        return attachment.model_copy(
            update={
                "kind": kind,
                "saved_path": str(dest),
                "size_bytes": len(content),
                "is_protected": is_protected,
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


def _dedupe(dest: Path, content: bytes) -> Path:
    """Keep re-runs idempotent but never clobber a different file.

    Same name + same bytes → overwrite in place (idempotent re-ingest).
    Same name + different bytes → write alongside as name_2.ext, name_3.ext...
    """
    if not dest.exists() or dest.read_bytes() == content:
        return dest
    for n in range(2, 100):
        alt = dest.with_name(f"{dest.stem}_{n}{dest.suffix}")
        if not alt.exists() or alt.read_bytes() == content:
            return alt
    return dest.with_name(f"{dest.stem}_overflow{dest.suffix}")


def _safe_name(name: str) -> str:
    """Prevent path traversal / odd characters in an attachment filename."""
    name = Path(name).name  # strip any directory component
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    return name or "attachment"
