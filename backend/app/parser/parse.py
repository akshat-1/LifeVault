"""Deterministic natural-language quick-capture parser (PLAN.md §2D).

Stages run in a fixed order over the original text. Each stage *claims* character spans;
later stages ignore claimed text. Spans marked ``strip`` are removed to build the title.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.parser.dates import fallback_date, find_dates, local_end_of_day_iso
from app.util.timeutil import to_iso

BUCKET_TAGS = {
    "bill": "bill", "rent": "bill", "iou": "bill", "pay": "bill",
    "work": "work", "job": "work", "pr": "work", "bug": "work",
    "plan": "plan", "trip": "plan", "goal": "plan",
    "win": "win", "done": "win",
}  # fmt: skip
CURRENCIES = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "$": "USD", "usd": "USD",
              "€": "EUR", "eur": "EUR"}  # fmt: skip
RECURRENCE_WORDS = {"weekly": "weekly", "week": "weekly", "monthly": "monthly", "month": "monthly",
                    "quarterly": "quarterly", "quarter": "quarterly", "yearly": "yearly",
                    "annually": "yearly", "year": "yearly"}  # fmt: skip

_DONE_PREFIX = re.compile(r"^\s*(?P<kw>done|finished|completed)\s*:\s*", re.I)
_HASHTAG = re.compile(r"(?<![\w#&])#(?P<tag>\w[\w-]*)", re.UNICODE)
_NUM = r"(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?"
_CUR = r"₹|rs\.?|inr|\$|usd|€|eur"
_MONEY_PREFIX = re.compile(
    rf"(?<![\w$₹€])(?P<cur>{_CUR})\s?(?P<num>{_NUM})(?P<k>k)?(?![\w,]|\.\d)", re.I
)
_MONEY_SUFFIX = re.compile(rf"(?<![\w.,])(?P<num>{_NUM})(?P<k>k)?\s?(?P<cur>{_CUR})(?!\w)", re.I)
_BARE_NUM = re.compile(rf"(?<![\w.,/:#-])(?P<num>{_NUM})(?P<k>k)?(?![\w/:%-]|[.,]\d)")
_RECURRENCE = re.compile(
    r"\b(?:(?P<adj>weekly|monthly|quarterly|yearly|annually)|every\s+(?P<unit>week|month|quarter|year))\b",
    re.I,
)
_NAME = r"[A-Z][\w'-]*(?:\s+[A-Z][\w'-]*)?"
_OWES = re.compile(rf"\b(?P<name>{_NAME})\s+owes\b", re.UNICODE)
_OWED_BY = re.compile(rf"\b(?i:owed\s+by)\s+(?P<name>{_NAME})", re.UNICODE)
_I_OWE = re.compile(rf"\b(?i:i\s+owe)\s+(?P<name>{_NAME})", re.UNICODE)
_PAY_TO = re.compile(rf"\b(?i:pay(?:\s+to)?)\s+(?P<name>{_NAME})", re.UNICODE)
_PAY_WORD = re.compile(r"\b(?:pay|paid|owes?|owed)\b", re.I)
_NOT_NAMES = {"I", "Rs", "INR", "USD", "EUR", "The", "My"}


@dataclass
class Span:
    start: int
    end: int
    kind: str
    value: Any
    text: str
    strip: bool = True


@dataclass
class ParseResult:
    title: str
    bucket: str
    bucket_source: str  # 'tag' | 'done_prefix' | 'inferred' | 'default'
    status: str
    tags: list[str]
    amount: float | None
    currency: str
    direction: str | None
    counterparty: str | None
    due_date: str | None
    recurrence: str
    completed_at: str | None
    spans: list[Span] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["spans"] = [{k: v for k, v in s.items() if k != "strip"} for s in d["spans"]]
        return d


def _to_amount(num: str, k: str | None) -> float:
    value = float(num.replace(",", ""))
    return round(value * 1000 if k else value, 2)


class _Claims:
    def __init__(self) -> None:
        self.spans: list[Span] = []

    def is_free(self, start: int, end: int) -> bool:
        return all(end <= s.start or start >= s.end for s in self.spans)

    def add(self, span: Span) -> None:
        self.spans.append(span)


def _clean_title(text: str, spans: list[Span]) -> str:
    chars = list(text)
    for s in spans:
        if s.strip:
            for i in range(s.start, s.end):
                chars[i] = " "
    title = "".join(chars)
    title = re.sub(r"\s+([,.;:!?])", r"\1", title)
    title = re.sub(r"\s{2,}", " ", title).strip()
    title = re.sub(r"^[\s,.;:\-–—]+|[\s,;:\-–—]+$", "", title)
    title = re.sub(r"\b(?:due|on|by|for|at)$", "", title, flags=re.I).strip(" ,;:-")
    if title and title[0].islower():
        title = title[0].upper() + title[1:]
    return title or "Untitled"


def parse(text: str, now: datetime, tz: ZoneInfo) -> ParseResult:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    text = text[:2000]
    claims = _Claims()
    status, completed_at = "pending", None
    bucket, bucket_source = None, "default"

    # 1. Done prefix
    if m := _DONE_PREFIX.match(text):
        status, completed_at = "done", to_iso(now)
        claims.add(Span(m.start(), m.end(), "status", "done", m.group(0)))

    # 2. Hashtags (all become tags; the first routing tag picks the bucket)
    tags: list[str] = []
    for m in _HASHTAG.finditer(text):
        tag = m["tag"].lower()
        if tag not in tags:
            tags.append(tag)
        claims.add(Span(m.start(), m.end(), "tag", tag, m.group(0)))
        if bucket is None and tag in BUCKET_TAGS:
            bucket, bucket_source = BUCKET_TAGS[tag], "tag"

    # 3. Explicit currency amounts (first one wins)
    amount, currency = None, "INR"
    for pattern in (_MONEY_PREFIX, _MONEY_SUFFIX):
        if amount is not None:
            break
        for m in pattern.finditer(text):
            if claims.is_free(m.start(), m.end()):
                amount = _to_amount(m["num"], m["k"])
                currency = CURRENCIES[m["cur"].lower()]
                claims.add(
                    Span(
                        m.start(),
                        m.end(),
                        "amount",
                        {"amount": amount, "currency": currency},
                        m.group(0),
                    )
                )
                break

    # 4. Recurrence
    recurrence = "none"
    for m in _RECURRENCE.finditer(text):
        if claims.is_free(m.start(), m.end()):
            recurrence = RECURRENCE_WORDS[(m["adj"] or m["unit"]).lower()]
            claims.add(Span(m.start(), m.end(), "recurrence", recurrence, m.group(0)))
            break

    # 5. Dates (deterministic grammar first, dateparser only on an isolated "due ..." span)
    due_date = None
    matches = find_dates(text, now, tz, claims.is_free)
    match = matches[0] if matches else fallback_date(text, now, tz, claims.is_free)
    if match is not None:
        due_date = local_end_of_day_iso(match.day, tz)
        claims.add(Span(match.start, match.end, "due_date", due_date, match.text))

    # 6. Counterparty & direction (kept in the title: "Rahul owes me" reads well)
    direction, counterparty, iou = None, None, False
    for pattern, dir_, is_iou in (
        (_OWES, "receivable", True), (_OWED_BY, "receivable", True),
        (_I_OWE, "payable", True), (_PAY_TO, "payable", False),
    ):  # fmt: skip
        for m in pattern.finditer(text):
            name = m["name"].strip()
            if name.split()[0] in _NOT_NAMES or not claims.is_free(m.start("name"), m.end("name")):
                continue
            direction, counterparty, iou = dir_, name, is_iou
            claims.add(Span(m.start("name"), m.end("name"), "counterparty",
                            {"name": name, "direction": dir_}, name, strip=False))  # fmt: skip
            break
        if counterparty:
            break

    # 7. Bare amounts, only when the text is clearly about money
    if amount is None and (iou or bucket == "bill" or _PAY_WORD.search(text)):
        for m in _BARE_NUM.finditer(text):
            if claims.is_free(m.start(), m.end()):
                amount = _to_amount(m["num"], m["k"])
                claims.add(
                    Span(
                        m.start(),
                        m.end(),
                        "amount",
                        {"amount": amount, "currency": currency},
                        m.group(0),
                    )
                )
                break

    # Bucket resolution
    if bucket is None:
        if status == "done":
            bucket, bucket_source = "win", "done_prefix"
        elif amount is not None or iou or _PAY_WORD.search(text):
            bucket, bucket_source = "bill", "inferred"
        else:
            bucket, bucket_source = "work", "default"
    if bucket == "bill" and direction is None:
        direction = "payable"

    spans = sorted(claims.spans, key=lambda s: s.start)
    return ParseResult(
        title=_clean_title(text, spans),
        bucket=bucket,
        bucket_source=bucket_source,
        status=status,
        tags=tags,
        amount=amount,
        currency=currency,
        direction=direction,
        counterparty=counterparty,
        due_date=due_date,
        recurrence=recurrence,
        completed_at=completed_at,
        spans=spans,
    )
