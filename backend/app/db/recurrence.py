"""Recurring due-date arithmetic in the user's local wall-clock time."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from app.util.timeutil import from_iso, to_iso

_STEPS = {
    "weekly": relativedelta(weeks=1),
    "monthly": relativedelta(months=1),
    "quarterly": relativedelta(months=3),
    "yearly": relativedelta(years=1),
}


def next_due(due_iso: str, recurrence: str, tz: ZoneInfo) -> str:
    """Advance one cycle. relativedelta clamps month ends (Jan 31 -> Feb 28/29).

    Arithmetic happens on local wall time so a bill due at 23:59 local stays at 23:59
    local across DST changes. Known limitation (no anchor-day column in the schema):
    after clamping, later cycles keep the clamped day (31 -> 28 -> 28).
    """
    try:
        step = _STEPS[recurrence]
    except KeyError as exc:
        raise ValueError(f"not a recurring cadence: {recurrence!r}") from exc
    local = from_iso(due_iso).astimezone(tz)
    return to_iso(local + step)
