"""Deterministic relative/absolute date grammar. Everything resolves against an injected `now`."""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from app.util.timeutil import to_iso

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}  # fmt: skip
WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tues": 1, "tue": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thurs": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}  # fmt: skip
_FULL_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_SHORT_WEEKDAYS = "mon|tues|tue|wed|thurs|thu|fri|sat|sun"
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                 "seven": 7, "eight": 8, "nine": 9, "ten": 10}  # fmt: skip
# Optional lead-in words are part of the span so they are stripped from the title too.
GLUE = r"(?:\b(?:due|on|by|before|from)\s+)?"
END_OF_DAY = time(23, 59, 59)


@dataclass(frozen=True)
class DateMatch:
    start: int
    end: int
    day: date
    text: str


def _clamp_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _next_day_of_month(today: date, dom: int) -> date:
    candidate = _clamp_day(today.year, today.month, dom)
    if candidate >= today:
        return candidate
    nxt = today + relativedelta(months=1)
    return _clamp_day(nxt.year, nxt.month, dom)


def _next_month_day(today: date, month: int, day: int, year: int | None) -> date | None:
    if year is not None:
        try:
            return date(year, month, day)
        except ValueError:
            return None
    if day > calendar.monthrange(2000, month)[1]:  # 2000 is a leap year: allows Feb 29
        return None
    for y in (today.year, today.year + 1, today.year + 2, today.year + 3, today.year + 4):
        try:
            d = date(y, month, day)
        except ValueError:
            continue  # Feb 29 in a non-leap year
        if d >= today:
            return d
    return None


def _weekday(today: date, which: str | None, wd: int) -> date:
    if which == "next":
        # "next friday" = that weekday in next week (weeks start Monday).
        next_monday = today + timedelta(days=7 - today.weekday())
        return next_monday + timedelta(days=wd)
    delta = (wd - today.weekday()) % 7  # plain / this / coming: soonest, today included
    return today + timedelta(days=delta)


Resolver = Callable[[re.Match[str], date], "date | None"]


def _r_iso(m: re.Match[str], today: date) -> date | None:
    try:
        return date(int(m["y"]), int(m["m"]), int(m["d"]))
    except ValueError:
        return None


def _r_day_month(m: re.Match[str], today: date) -> date | None:
    year = int(m["y"]) if m["y"] else None
    return _next_month_day(today, MONTHS[m["mon"].lower()], int(m["d"]), year)


def _r_relative_word(m: re.Match[str], today: date) -> date | None:
    word = re.sub(r"\s+", " ", m["w"].lower())
    offsets = {
        "yesterday": -1,  # backfilling something already overdue
        "today": 0,
        "tonight": 0,
        "tomorrow": 1,
        "tmrw": 1,
        "tmr": 1,
        "day after tomorrow": 2,
    }
    return today + timedelta(days=offsets[word])


def _r_in_n(m: re.Match[str], today: date) -> date | None:
    raw = m["n"].lower()
    n = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
    unit = m["unit"].lower()
    if n > 3650:
        return None
    step = {"day": relativedelta(days=n), "week": relativedelta(weeks=n),
            "month": relativedelta(months=n), "year": relativedelta(years=n)}[unit]  # fmt: skip
    return today + step


def _r_next_period(m: re.Match[str], today: date) -> date | None:
    unit = m["unit"].lower()
    if unit == "week":
        return today + timedelta(days=7 - today.weekday())  # next Monday
    if unit == "month":
        return (today + relativedelta(months=1)).replace(day=1)
    return date(today.year + 1, 1, 1)


def _r_weekday(m: re.Match[str], today: date) -> date | None:
    which = m["which"].lower() if m["which"] else None
    return _weekday(today, which, WEEKDAYS[m["wd"].lower()])


def _r_ordinal(m: re.Match[str], today: date) -> date | None:
    dom = int(m["d"])
    return _next_day_of_month(today, dom) if 1 <= dom <= 31 else None


_NUM = r"(?P<n>\d{1,4}|an?|one|two|three|four|five|six|seven|eight|nine|ten)"
# Ordered: most specific first. Earlier matches claim their span.
RULES: list[tuple[re.Pattern[str], Resolver]] = [
    (re.compile(GLUE + r"\b(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})\b", re.I), _r_iso),
    (re.compile(GLUE + r"\b(?:the\s+)?(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?"
                rf"(?P<mon>{_MONTH_RE})\b\.?(?:,?\s+(?P<y>\d{{4}})\b)?", re.I), _r_day_month),
    (re.compile(GLUE + rf"\b(?P<mon>{_MONTH_RE})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b"
                r"(?:,?\s+(?P<y>\d{4})\b)?", re.I), _r_day_month),
    (re.compile(GLUE + r"\b(?P<w>day\s+after\s+tomorrow|yesterday|today|tonight|tomorrow|tmrw|tmr)"
                r"\b", re.I),
     _r_relative_word),
    (re.compile(GLUE + rf"\bin\s+{_NUM}\s+(?P<unit>day|week|month|year)s?\b", re.I), _r_in_n),
    (re.compile(GLUE + r"\bnext\s+(?P<unit>week|month|year)\b", re.I), _r_next_period),
    (re.compile(GLUE + rf"\b(?:(?P<which>next|this|coming)\s+)?(?P<wd>{_FULL_WEEKDAYS})\b", re.I),
     _r_weekday),
    # Abbreviated weekdays only with an explicit lead-in, to avoid "sat exam" / "sun cream".
    (re.compile(r"(?:\b(?:due|on|by|before)\s+(?:(?P<which>next|this|coming)\s+)?|"
                r"\b(?P<which2>next|this|coming)\s+)"
                rf"(?P<wd>{_SHORT_WEEKDAYS})\b\.?", re.I),
     lambda m, t: _weekday(t, (m["which"] or m["which2"] or "").lower() or None,
                           WEEKDAYS[m["wd"].lower()])),
    (re.compile(GLUE + r"\b(?:the\s+)?(?P<d>\d{1,2})(?:st|nd|rd|th)\b", re.I), _r_ordinal),
]  # fmt: skip


def local_end_of_day_iso(day: date, tz: ZoneInfo) -> str:
    """Date-only due dates mean 'by the end of that local day'."""
    return to_iso(datetime.combine(day, END_OF_DAY, tzinfo=tz))


def find_dates(
    text: str, now: datetime, tz: ZoneInfo, is_free: Callable[[int, int], bool]
) -> list[DateMatch]:
    today = now.astimezone(tz).date()
    found: list[DateMatch] = []
    for pattern, resolve in RULES:
        for m in pattern.finditer(text):
            if not is_free(m.start(), m.end()):
                continue
            day = resolve(m, today)
            if day is not None:
                found.append(DateMatch(m.start(), m.end(), day, m.group(0)))
                return found  # first (highest-priority) date wins; one due date per capture
    return found


_FALLBACK = re.compile(r"\b(?:due|by)\s+(?P<span>[\w,/ ]{3,30}?)(?=\s*(?:$|[#;.!?]))", re.I)


def fallback_date(
    text: str, now: datetime, tz: ZoneInfo, is_free: Callable[[int, int], bool]
) -> DateMatch | None:
    """Last resort: hand an isolated 'due <...>' span to dateparser with a fixed base."""
    m = _FALLBACK.search(text)
    if not m or not is_free(m.start(), m.end()):
        return None
    import dateparser  # lazy: slow to import

    local_now = now.astimezone(tz).replace(tzinfo=None)
    parsed = dateparser.parse(
        m["span"],
        languages=["en"],
        settings={
            "RELATIVE_BASE": local_now,
            "PREFER_DATES_FROM": "future",
            "RETURN_AS_TIMEZONE_AWARE": False,
            "STRICT_PARSING": False,
        },
    )
    if parsed is None:
        return None
    return DateMatch(m.start(), m.end(), parsed.date(), m.group(0))
