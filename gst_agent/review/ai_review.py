"""Claude-assisted layer: email→client classification and exception summaries.

The LLM is advisory only. For classification it returns a best-guess client code plus
a 0..1 confidence; the :class:`ClientMatcher` still applies the confidence gate, so a
low-confidence guess is quarantined, never auto-filed. For review it turns the rules
engine's structured findings into a short CA-readable summary — it does not invent or
suppress findings.

Anthropic is imported lazily; if no API key is configured, classification returns
"unknown" (→ quarantine) and summaries fall back to a plain text list, so the pipeline
runs fully offline.
"""

from __future__ import annotations

import json

from ..models import Client, EmailMessage, ReviewIssue


class AiReviewer:
    def __init__(
        self,
        api_key: str,
        *,
        classify_model: str = "claude-haiku-4-5",
        review_model: str = "claude-sonnet-5",
    ) -> None:
        self._api_key = api_key
        self._classify_model = classify_model
        self._review_model = review_model
        self._client = None

    def _anthropic(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic(api_key=self._api_key)
        return self._client

    # --- Email → client classification -----------------------------------
    def classify_client(
        self, email: EmailMessage, clients: list[Client]
    ) -> tuple[str | None, float]:
        if not self._api_key:
            return None, 0.0

        roster = "\n".join(f"- {c.code}: {c.name} (GSTIN {c.gstin})" for c in clients)
        prompt = (
            "You match an incoming email to exactly one GST client from a roster.\n"
            "Return ONLY JSON: {\"code\": \"<client code or null>\", "
            "\"confidence\": <0..1>}.\n"
            "Use null if you cannot tell.\n\n"
            f"Roster:\n{roster}\n\n"
            f"Email from: {email.sender}\n"
            f"Subject: {email.subject}\n"
            f"Body:\n{email.body[:2000]}\n"
        )
        try:
            resp = self._anthropic().messages.create(
                model=self._classify_model,
                max_tokens=200,
                messages=[{"role": "user", "content": prompt}],
            )
            text = _first_text(resp)
            data = json.loads(_json_slice(text))
            code = data.get("code")
            confidence = float(data.get("confidence", 0.0))
            return (code if code else None), confidence
        except Exception:
            # Any failure → treat as "cannot classify" so the email is quarantined.
            return None, 0.0

    # --- Exception summary ----------------------------------------------
    def summarise_issues(self, client: Client, issues: list[ReviewIssue]) -> str:
        plain = _plain_summary(client, issues)
        if not self._api_key or not issues:
            return plain
        try:
            findings = "\n".join(
                f"- [{i.severity.value}] {i.code}: {i.message}" for i in issues
            )
            resp = self._anthropic().messages.create(
                model=self._review_model,
                max_tokens=600,
                messages=[
                    {
                        "role": "user",
                        "content": (
                            f"You are assisting a Chartered Accountant reviewing GST "
                            f"filing exceptions for client {client.name} (GSTIN "
                            f"{client.gstin}). Summarise these findings concisely for "
                            f"the CA, grouped by severity, with the single most "
                            f"important action first. Do not invent issues beyond the "
                            f"list.\n\n{findings}"
                        ),
                    }
                ],
            )
            return _first_text(resp) or plain
        except Exception:
            return plain


def _plain_summary(client: Client, issues: list[ReviewIssue]) -> str:
    if not issues:
        return f"{client.name}: no exceptions found."
    lines = [f"{client.name} (GSTIN {client.gstin}) — {len(issues)} exception(s):"]
    for i in issues:
        lines.append(f"  • [{i.severity.value}] {i.message}")
    return "\n".join(lines)


def _first_text(resp) -> str:
    for block in resp.content:
        if getattr(block, "type", None) == "text":
            return block.text
    return ""


def _json_slice(text: str) -> str:
    """Extract the first {...} JSON object from a model response."""
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text
