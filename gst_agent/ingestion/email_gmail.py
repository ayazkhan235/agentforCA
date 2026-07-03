"""Mail source: pull candidate GST-data emails and their attachment bytes.

``MailSource`` is the interface the pipeline depends on. Two implementations:

- ``GmailMailSource`` — real Gmail API (google-api-python-client). Lazy-imports the
  Google libraries so the rest of the package (and the tests) don't need them.
- ``MockMailSource`` — an in-memory list of emails, for tests and offline dev.

Each ``fetch`` yields a ``FetchedEmail`` = the parsed :class:`EmailMessage` plus a
``{filename: bytes}`` map of attachment contents, so the caller can file them.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..models import Attachment, EmailMessage


@dataclass
class FetchedEmail:
    message: EmailMessage
    contents: dict[str, bytes]


class MailSource(Protocol):
    def fetch(self, query: str | None = None) -> list[FetchedEmail]: ...


class MockMailSource:
    """In-memory mail source for tests / offline dev."""

    def __init__(self, emails: list[FetchedEmail]) -> None:
        self._emails = emails

    def fetch(self, query: str | None = None) -> list[FetchedEmail]:
        return list(self._emails)


class GmailMailSource:
    """Gmail API implementation.

    Requires OAuth credentials (see ``.env`` GMAIL_* paths). The Google libraries are
    imported lazily inside methods so importing this module never requires them.
    """

    _SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

    def __init__(self, credentials_path: str, token_path: str) -> None:
        self._credentials_path = credentials_path
        self._token_path = token_path
        self._service = None

    def _get_service(self):
        if self._service is not None:
            return self._service

        import os

        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        creds = None
        if os.path.exists(self._token_path):
            creds = Credentials.from_authorized_user_file(self._token_path, self._SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    self._credentials_path, self._SCOPES
                )
                creds = flow.run_local_server(port=0)
            with open(self._token_path, "w") as fh:
                fh.write(creds.to_json())

        self._service = build("gmail", "v1", credentials=creds)
        return self._service

    def fetch(self, query: str | None = None) -> list[FetchedEmail]:
        service = self._get_service()
        out: list[FetchedEmail] = []
        page_token: str | None = None
        while True:  # walk ALL result pages — one page silently drops mail
            listing = (
                service.users()
                .messages()
                .list(userId="me", q=query or "", pageToken=page_token)
                .execute()
            )
            for ref in listing.get("messages", []):
                full = (
                    service.users()
                    .messages()
                    .get(userId="me", id=ref["id"], format="full")
                    .execute()
                )
                out.append(self._parse(service, full))
            page_token = listing.get("nextPageToken")
            if not page_token:
                return out

    def _parse(self, service, full: dict) -> FetchedEmail:
        headers = {h["name"].lower(): h["value"] for h in full["payload"].get("headers", [])}
        attachments: list[Attachment] = []
        contents: dict[str, bytes] = {}

        def walk(part: dict) -> None:
            filename = part.get("filename")
            body = part.get("body", {})
            if filename and (body.get("attachmentId") or body.get("data")):
                if body.get("attachmentId"):
                    att = (
                        service.users()
                        .messages()
                        .attachments()
                        .get(userId="me", messageId=full["id"], id=body["attachmentId"])
                        .execute()
                    )
                    raw = base64.urlsafe_b64decode(att["data"])
                else:
                    raw = base64.urlsafe_b64decode(body["data"])
                key = filename
                n = 2
                while key in contents:   # two same-named attachments in one email
                    key = f"{Path(filename).stem}_{n}{Path(filename).suffix}"
                    n += 1
                attachments.append(
                    Attachment(
                        filename=key,
                        content_type=part.get("mimeType", "application/octet-stream"),
                        size_bytes=len(raw),
                    )
                )
                contents[key] = raw
            for sub in part.get("parts", []) or []:
                walk(sub)

        walk(full["payload"])

        message = EmailMessage(
            message_id=full["id"],
            sender=headers.get("from", ""),
            subject=headers.get("subject", ""),
            body=_extract_text(full["payload"]),
            attachments=attachments,
        )
        return FetchedEmail(message=message, contents=contents)


def _extract_text(payload: dict) -> str:
    """Best-effort plain-text body extraction from a Gmail payload tree."""
    if payload.get("mimeType") == "text/plain":
        data = payload.get("body", {}).get("data")
        if data:
            return base64.urlsafe_b64decode(data).decode("utf-8", "replace")
    for part in payload.get("parts", []) or []:
        text = _extract_text(part)
        if text:
            return text
    return ""
