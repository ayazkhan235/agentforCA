"""SMTP email notifier with timeout + bounded retry.

A scheduled, unattended run must never hang on a dead SMTP server (timeout)
and should survive a transient network blip (retry). Failures after the last
attempt propagate to the caller — the orchestrator's _safe_notify downgrades
them to a log line so a completed job is never lost to a mail error.
"""

from __future__ import annotations

import logging
import smtplib
import time
from email.message import EmailMessage as _Email

log = logging.getLogger("gst_agent.notify.email")

_ATTEMPTS = 3
_BACKOFF_SECONDS = (2, 8)   # wait between attempts 1→2 and 2→3


class EmailNotifier:
    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        sender: str,
        recipients: str,
        timeout: float = 30.0,
    ) -> None:
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._sender = sender
        self._recipients = [r.strip() for r in recipients.split(",") if r.strip()]
        self._timeout = timeout

    def send(self, subject: str, body: str) -> None:
        msg = _Email()
        msg["From"] = self._sender
        msg["To"] = ", ".join(self._recipients)
        msg["Subject"] = subject
        msg.set_content(body)

        last_exc: Exception | None = None
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                self._send_once(msg)
                return
            except (smtplib.SMTPException, OSError) as exc:
                last_exc = exc
                log.warning("SMTP send failed (attempt %d/%d): %s",
                            attempt, _ATTEMPTS, exc)
                if attempt < _ATTEMPTS:
                    time.sleep(_BACKOFF_SECONDS[attempt - 1])
        raise last_exc  # type: ignore[misc]  # loop always sets it before falling through

    def _send_once(self, msg: _Email) -> None:
        # Port 465 is implicit TLS (SMTPS); everything else (587, 25) is
        # plain SMTP upgraded with STARTTLS.
        if self._port == 465:
            with smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout) as smtp:
                if self._user:
                    smtp.login(self._user, self._password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as smtp:
                smtp.starttls()
                if self._user:
                    smtp.login(self._user, self._password)
                smtp.send_message(msg)
