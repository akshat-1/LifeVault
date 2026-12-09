"""Read-side summaries: the Pulse digest and Markdown standup / brag-doc / weekly review."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from app.db.repo_items import list_items
from app.db.repo_payments import list_payments
from app.util.timeutil import from_iso, to_iso
from app.vault.session import VaultSession

SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€"}


def money(amount: float | None, currency: str | None) -> str:
    if amount is None:
        return ""
    cur = currency or "INR"
    sym = SYMBOLS.get(cur)
    if cur == "INR":  # Indian grouping: 1,20,000
        whole, frac = f"{amount:.2f}".split(".")
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        text = ",".join([*groups, tail]) if groups else tail
        text = text if frac == "00" else f"{text}.{frac}"
    else:
        text = f"{amount:,.2f}".removesuffix(".00")
    return f"{sym}{text}" if sym else f"{text} {cur}"


def digest(s: VaultSession, now: datetime) -> dict[str, Any]:
    """What needs money soon, what work needs focus, what was done recently."""
    now_iso = to_iso(now)
    soon3 = to_iso(now + timedelta(days=3))
    soon7 = to_iso(now + timedelta(days=7))
    local_now = now.astimezone(s.tz)
    month_start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month = (month_start + timedelta(days=32)).replace(day=1)

    open_bills = [i for i in list_items(s, bucket="bill", limit=1000) if i["status"] != "done"]
    payable = [b for b in open_bills if b["direction"] != "receivable" and b["due_date"]]
    overdue = [b for b in payable if b["due_date"] < now_iso]
    due_soon = [b for b in payable if now_iso <= b["due_date"] <= soon3]
    focus = [
        w for w in list_items(s, bucket="work", limit=1000)
        if w["status"] != "done" and w["priority"] == "high"
        and (w["due_date"] is None or w["due_date"] <= soon7)
    ]  # fmt: skip
    pending_month: dict[str, float] = defaultdict(float)
    for b in payable:
        if b["amount"] and from_iso(b["due_date"]) < next_month:
            pending_month[b["currency"] or "INR"] += b["amount"]
    week_ago = to_iso(now - timedelta(days=7))
    recent_done = [
        i for i in list_items(s, status="done", limit=1000)
        if i["completed_at"] and i["completed_at"] >= week_ago
    ]  # fmt: skip
    recent_done.sort(key=lambda i: i["completed_at"], reverse=True)
    receivable = [b for b in open_bills if b["direction"] == "receivable"]
    return {
        "generated_at": now_iso,
        "overdue_bills": overdue,
        "bills_due_soon": due_soon,
        "focus_work": focus,
        "recent_wins": recent_done[:10],
        "owed_to_me": receivable,
        "pending_this_month": [
            {"currency": c, "amount": round(a, 2), "display": money(a, c)}
            for c, a in sorted(pending_month.items())
        ],
        "counts": {"overdue": len(overdue), "due_soon": len(due_soon), "focus": len(focus)},
    }


STYLES = {
    "standup": "Standup",
    "brag": "Brag Doc",
    "weekly": "Weekly Review",
}
BUCKET_HEADINGS = {
    "work": "Work shipped",
    "win": "Wins",
    "plan": "Plans completed",
    "bill": "Bills settled",
}


def markdown_report(s: VaultSession, start: datetime, end: datetime, style: str) -> str:
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    start_iso, end_iso = to_iso(start), to_iso(end)
    fmt = "%d %b %Y"
    lines = [
        f"# {STYLES[style]}: {start.astimezone(s.tz).strftime(fmt)} to "
        f"{end.astimezone(s.tz).strftime(fmt)}",
        "",
    ]
    done = [
        i for i in list_items(s, status="done", limit=1000)
        if i["completed_at"] and start_iso <= i["completed_at"] <= end_iso
    ]  # fmt: skip
    done.sort(key=lambda i: i["completed_at"])
    by_bucket: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in done:
        by_bucket[item["bucket"]].append(item)
    order = ["win", "work", "plan", "bill"] if style == "brag" else ["work", "win", "plan", "bill"]
    if not done:
        lines += ["_Nothing completed in this period._", ""]
    for bucket in order:
        items = by_bucket.get(bucket)
        if not items:
            continue
        lines.append(f"## {BUCKET_HEADINGS[bucket]}")
        for i in items:
            when = from_iso(i["completed_at"]).astimezone(s.tz).strftime("%a %d %b")
            tags = " ".join(f"`#{t}`" for t in i["tags"])
            extra = f" ({money(i['amount'], i['currency'])})" if i["amount"] else ""
            lines.append(f"- {i['title']}{extra}, {when} {tags}".rstrip())
            if style == "brag" and i["notes"]:
                lines.append(f"  - {i['notes'].splitlines()[0]}")
        lines.append("")

    if style in ("weekly", "standup"):
        payments = list_payments(s, paid_from=start_iso, paid_to=end_iso)
        if payments:
            totals: dict[str, float] = defaultdict(float)
            for p in payments:
                totals[p["currency"]] += p["amount"]
            lines.append("## Payments made")
            lines.append(
                "Total: "
                + ", ".join(money(a, c) for c, a in sorted(totals.items()))
                + f" across {len(payments)} payment{'s' if len(payments) != 1 else ''}"
            )
            lines.append("")
        horizon = to_iso(end + timedelta(days=7))
        upcoming = [
            i for i in list_items(s, limit=1000)
            if i["status"] != "done" and i["due_date"] and i["due_date"] <= horizon
        ]  # fmt: skip
        if upcoming:
            lines.append("## Up next" if style == "standup" else "## Coming up (next 7 days)")
            for i in upcoming:
                due = from_iso(i["due_date"]).astimezone(s.tz).strftime("%a %d %b")
                extra = f" ({money(i['amount'], i['currency'])})" if i["amount"] else ""
                flag = " **overdue**" if i["due_date"] < end_iso else ""
                lines.append(f"- {i['title']}{extra}, due {due}{flag}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
