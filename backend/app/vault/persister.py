"""Debounced write-back of the in-memory vault to the encrypted on-disk mirror."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)


class Persister:
    """Coalesces bursts of writes: flush after `debounce` s of quiet, at most `max_delay` s late.

    Thread-based so it works from FastAPI's threadpool and from plain tests alike.
    """

    def __init__(
        self,
        flush_fn: Callable[[], None],
        *,
        debounce: float,
        max_delay: float,
        outer_lock: threading.RLock | None = None,
    ) -> None:
        self._flush_fn = flush_fn
        # Lock order is always outer_lock -> _flush_lock -> _lock, so a timer-driven flush
        # can never deadlock against an owner that holds outer_lock and calls flush().
        self._outer = outer_lock or threading.RLock()
        self._debounce = debounce
        self._max_delay = max_delay
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._first_dirty: float | None = None
        self._seq = 0
        self._flushed_seq = 0
        self._closed = False
        self.last_error: Exception | None = None

    @property
    def dirty(self) -> bool:
        return self._seq != self._flushed_seq

    def mark_dirty(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._seq += 1
            now = time.monotonic()
            if self._first_dirty is None:
                self._first_dirty = now
            delay = min(self._debounce, max(0.0, self._first_dirty + self._max_delay - now))
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(delay, self._on_timer)
            self._timer.daemon = True
            self._timer.start()

    def _on_timer(self) -> None:
        try:
            self.flush()
        except Exception:  # keep dirty; the next write or lock() retries
            log.exception("background vault flush failed")

    def flush(self) -> None:
        """Write now if there are unsaved changes. Raises if the write fails."""
        with self._outer, self._flush_lock:
            with self._lock:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                target = self._seq
                if target == self._flushed_seq:
                    return
            try:
                self._flush_fn()
            except Exception as exc:
                self.last_error = exc
                raise
            with self._lock:
                self.last_error = None
                self._flushed_seq = target
                self._first_dirty = None if self._seq == target else time.monotonic()
                if self._seq != target and not self._closed:  # writes landed mid-flush
                    self._timer = threading.Timer(self._debounce, self._on_timer)
                    self._timer.daemon = True
                    self._timer.start()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
