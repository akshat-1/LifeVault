"""Hybrid Logical Clock producing fixed-width, lexicographically ordered strings."""

from __future__ import annotations

import threading

from app.util.timeutil import Clock

_WALL_DIGITS = 13
_COUNTER_DIGITS = 5
_MAX_COUNTER = 10**_COUNTER_DIGITS - 1


def format_hlc(wall_ms: int, counter: int) -> str:
    return f"{wall_ms:0{_WALL_DIGITS}d}.{counter:0{_COUNTER_DIGITS}d}"


def parse_hlc(value: str) -> tuple[int, int]:
    wall, _, counter = value.partition(".")
    if len(wall) != _WALL_DIGITS or len(counter) != _COUNTER_DIGITS:
        raise ValueError(f"malformed HLC timestamp: {value!r}")
    return int(wall), int(counter)


class HLC:
    def __init__(self, clock: Clock, last: str | None = None) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._wall, self._counter = parse_hlc(last) if last else (0, 0)

    def _physical_ms(self) -> int:
        return int(self._clock.now().timestamp() * 1000)

    def _tick(self, wall: int) -> str:
        if wall > self._wall:
            self._wall, self._counter = wall, 0
        else:
            self._counter += 1
            if self._counter > _MAX_COUNTER:  # pathological burst: borrow from the next ms
                self._wall, self._counter = self._wall + 1, 0
        return format_hlc(self._wall, self._counter)

    def now(self) -> str:
        with self._lock:
            return self._tick(self._physical_ms())

    def observe(self, remote: str | None) -> None:
        """Advance past a timestamp seen from another device (after a merge)."""
        if not remote:
            return
        r_wall, r_counter = parse_hlc(remote)
        with self._lock:
            if (r_wall, r_counter) > (self._wall, self._counter):
                self._wall, self._counter = r_wall, r_counter

    @property
    def last(self) -> str:
        with self._lock:
            return format_hlc(self._wall, self._counter)
