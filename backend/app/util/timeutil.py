"""Time helpers: one canonical ISO-8601 UTC format and injectable clocks."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Protocol

UTC = UTC


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current time as an aware UTC datetime."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Deterministic clock for tests; advance manually."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("FixedClock requires an aware datetime")
        self._now = start.astimezone(UTC)
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def advance(self, **kwargs: float) -> None:
        with self._lock:
            self._now = self._now + timedelta(**kwargs)

    def set(self, value: datetime) -> None:
        with self._lock:
            self._now = value.astimezone(UTC)


def to_iso(dt: datetime) -> str:
    """Canonical storage format: ``YYYY-MM-DDTHH:MM:SS.mmmZ`` (UTC, millisecond precision).

    Fixed width, so lexicographic order equals chronological order.
    """
    if dt.tzinfo is None:
        raise ValueError("naive datetimes are not allowed; attach a timezone")
    u = dt.astimezone(UTC)
    return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"


def from_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)
