"""Resolve an incoming email to a client.

Accuracy strategy (the firm's specific concern): **never silently guess**.

1. Deterministic signals first — these are effectively 100% accurate when they fire:
     - a *learned* sender→client mapping (built up over time),
     - the sender's email address on the client record,
     - the client's GSTIN appearing in the email body,
     - a client subject keyword.
2. AI fallback for the ambiguous remainder — an injected classifier callable
   (Claude in production) returns a best-guess client code + confidence.
3. Confidence gate — anything below ``threshold`` returns an *unmatched* result so
   the caller can quarantine it for one-click manual assignment. Nothing is filed
   into the wrong client's folder.

The AI classifier is injected (``ai_classify``) so this module is fully unit-testable
without any network calls.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from ..models import Client, ClientMatch, EmailMessage

# A GSTIN is 15 chars: 2 digit state code, 10-char PAN, entity digit, 'Z', checksum.
_GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]\d[A-Z]\d\b")

# RECOMMENDED CLIENT SUBJECT CONVENTION
# The CA should instruct every client to use this subject format when sending
# their monthly data (see README "Client onboarding email"):
#
#     GST <Company Name> <Month Year>     e.g.  "GST ABC Pvt Ltd June 2026"
#
# With the company name in the subject, matching hits the deterministic
# subject-keyword rule (0.90 confidence) even for a brand-new sender address —
# no AI call, no quarantine, and the attachment files into the right
# <CODE>/<MMYYYY>/ folder on the first run. Put each client's company name
# (and short name variants) in the clients.csv `keywords` column to make
# this work.
SUGGESTED_SUBJECT_FORMAT = "GST <Company Name> <Month Year>"

# Callable[[email, candidate clients], (client_code | None, confidence 0..1)]
AiClassifier = Callable[[EmailMessage, list[Client]], tuple[str | None, float]]


def extract_gstins(text: str) -> list[str]:
    return _GSTIN_RE.findall((text or "").upper())


class ClientMatcher:
    def __init__(
        self,
        clients: list[Client],
        *,
        threshold: float = 0.80,
        learned_lookup: Callable[[str], str | None] | None = None,
        ai_classify: AiClassifier | None = None,
    ) -> None:
        self._clients = clients
        self._by_code = {c.code: c for c in clients}
        self._threshold = threshold
        self._learned_lookup = learned_lookup or (lambda _sender: None)
        self._ai_classify = ai_classify

    def match(self, email: EmailMessage) -> ClientMatch:
        sender = _normalise_addr(email.sender)

        # 1a. Learned mapping (same sender seen before) — highest confidence.
        learned = self._learned_lookup(sender)
        if learned and learned in self._by_code:
            return ClientMatch(
                client_code=learned, confidence=1.0, method="sender",
                reason=f"known sender {sender}",
            )

        # 1b. Sender address on a client record.
        for client in self._clients:
            if sender in {_normalise_addr(a) for a in client.email_addresses}:
                return ClientMatch(
                    client_code=client.code, confidence=0.99, method="sender",
                    reason=f"sender {sender} on client record",
                )

        # 1c. GSTIN in the body.
        found = set(extract_gstins(f"{email.subject}\n{email.body}"))
        for client in self._clients:
            if client.gstin and client.gstin.upper() in found:
                return ClientMatch(
                    client_code=client.code, confidence=0.97, method="gstin",
                    reason=f"GSTIN {client.gstin} in body",
                )

        # 1d. Subject keyword.
        subject_l = email.subject.lower()
        for client in self._clients:
            for kw in client.subject_keywords:
                if kw and kw.lower() in subject_l:
                    return ClientMatch(
                        client_code=client.code, confidence=0.90, method="subject",
                        reason=f"subject keyword '{kw}'",
                    )

        # 2. AI fallback.
        if self._ai_classify is not None:
            code, confidence = self._ai_classify(email, self._clients)
            if code and code in self._by_code and confidence >= self._threshold:
                return ClientMatch(
                    client_code=code, confidence=confidence, method="ai",
                    reason="AI classification",
                )
            if code and code in self._by_code:
                # AI had a guess but wasn't confident enough — quarantine it.
                return ClientMatch(
                    client_code=None, confidence=confidence, method="unmatched",
                    reason=f"AI guess {code} below threshold {self._threshold}",
                )

        # 3. Nothing matched — quarantine for manual assignment.
        return ClientMatch(
            client_code=None, confidence=0.0, method="unmatched",
            reason="no deterministic or AI match",
        )


def _normalise_addr(addr: str) -> str:
    """Extract and lowercase the bare address from a possibly-decorated header value."""
    addr = (addr or "").strip()
    if "<" in addr and ">" in addr:
        addr = addr[addr.index("<") + 1 : addr.index(">")]
    return addr.strip().lower()
