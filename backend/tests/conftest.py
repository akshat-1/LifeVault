from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.util.timeutil import FixedClock
from app.vault.session import VaultSession

# Wednesday 2026-12-09 10:00 IST
NOW = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)
IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def tz() -> ZoneInfo:
    return IST


@pytest.fixture
def session(clock: FixedClock, tz: ZoneInfo) -> VaultSession:
    s = VaultSession.create_new(str(uuid.uuid4()), str(uuid.uuid4()), clock=clock, tz=tz)
    yield s
    with contextlib.suppress(Exception):
        s.close()


def restart(s: VaultSession) -> VaultSession:
    """Simulate a process restart: snapshot -> drop the in-memory DB -> load a fresh one."""
    image = s.serialize()
    clock, tz = s.clock, s.tz
    s.close()
    return VaultSession.from_image(image, clock=clock, tz=tz)
