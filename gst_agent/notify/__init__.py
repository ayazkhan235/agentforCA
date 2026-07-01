"""Completion / exception notifications to the CA team."""

from typing import Protocol


class Notifier(Protocol):
    def send(self, subject: str, body: str) -> None: ...


class NullNotifier:
    """No-op notifier (default when nothing is configured)."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> None:
        self.sent.append((subject, body))
