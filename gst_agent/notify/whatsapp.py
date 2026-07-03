"""WhatsApp Business API notifier (Meta Cloud API).

Sends a plain text message. In production, business-initiated messages outside the
24-hour service window must use an approved *utility* template; adapt ``send`` to your
approved template once you have one.
"""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger("gst_agent.notify.whatsapp")


class WhatsAppNotifier:
    def __init__(self, phone_id: str, token: str, recipients: str) -> None:
        self._phone_id = phone_id
        self._token = token
        self._recipients = [r.strip() for r in recipients.split(",") if r.strip()]

    def send(self, subject: str, body: str) -> None:
        url = f"https://graph.facebook.com/v20.0/{self._phone_id}/messages"
        text = f"*{subject}*\n\n{body}"
        failures = 0
        for to in self._recipients:   # one bad number must not block the rest
            try:
                httpx.post(
                    url,
                    headers={"Authorization": f"Bearer {self._token}"},
                    json={
                        "messaging_product": "whatsapp",
                        "to": to,
                        "type": "text",
                        "text": {"body": text[:4000]},
                    },
                    timeout=30.0,
                ).raise_for_status()
            except httpx.HTTPError as exc:
                failures += 1
                log.warning("WhatsApp send to %s failed: %s", to, exc)
        if failures == len(self._recipients) and self._recipients:
            raise RuntimeError("WhatsApp notification failed for every recipient")
