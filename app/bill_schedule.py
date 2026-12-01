from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from statistics import median
from typing import Any

from app.models import AppData, ManualBill, StreamRecord
from app.stream_review import normalize_merchant, parse_plaid_date
from app.transaction_discovery import (
    checking_transactions,
    group_merchants,
    infer_cadence,
)

MIN_MONTH_SAMPLES = 3
MIN_DAY_VOTES = 2
MIN_CONFIDENCE = 0.6
AMOUNT_TOLERANCE = 0.35


def bill_matches_merchant(bill: ManualBill, norm: str, display_name: str) -> bool:
    bn = normalize_merchant(bill.desc)
    if not bn or not norm:
        return False
    dn = normalize_merchant(display_name)
    if bn == norm or bn in norm or norm in bn:
        return True
    if dn and (bn == dn or bn in dn or dn in bn):
        return True
    return False


def _monthly_payment_days(dates: list[date]) -> list[int]:
    """One debit day per calendar month (latest in month if multiple)."""
    by_month: dict[str, date] = {}
    for d in sorted(dates):
        mk = d.strftime("%Y-%m")
        by_month[mk] = d
    return [d.day for d in by_month.values()]


def infer_monthly_payment_day(dates: list[date]) -> tuple[int | None, int, float]:
    days = _monthly_payment_days(dates)
    if len(days) < MIN_MONTH_SAMPLES:
        return None, len(days), 0.0
    counts = Counter(days)
    day, votes = counts.most_common(1)[0]
    conf = votes / len(days)
    if votes < MIN_DAY_VOTES or conf < MIN_CONFIDENCE:
        return None, len(days), conf
    return day, len(days), conf


def _amount_compatible(bill_amt: float, amounts: list[float]) -> bool:
    if not amounts or bill_amt <= 0:
        return True
    med = median(amounts)
    if med <= 0:
        return True
    return abs(med - bill_amt) / bill_amt <= AMOUNT_TOLERANCE


def _best_outflow_group(
    groups: list[Any], bill: ManualBill
) -> Any | None:
    matches = [
        g
        for g in groups
        if g.direction == "outflow"
        and bill_matches_merchant(bill, g.norm, g.display_name)
    ]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    scored = []
    for g in matches:
        amt_ok = 1 if _amount_compatible(bill.amt, g.amounts) else 0
        scored.append((amt_ok, len(g.dates), g))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return scored[0][2]


def _next_monthly_on_day(after: date, day: int) -> date:
    d = date(after.year, after.month, min(day, 28))
    if d <= after:
        if after.month == 12:
            d = date(after.year + 1, 1, min(day, 28))
        else:
            d = date(after.year, after.month + 1, min(day, 28))
    return d


def refresh_bill_days_from_transactions(data: AppData) -> tuple[AppData, list[str]]:
    """Infer monthly bill debit days from checking history; respect day_locked."""
    hints: list[str] = []
    months_back = max(6, min(data.transactions_lookback_days // 30, 24))
    since = date.today() - timedelta(days=months_back * 31)
    groups = group_merchants(checking_transactions(data), since)
    today = date.today()

    for bill in data.manual_bills:
        if bill.day_locked or not bill.desc:
            continue
        g = _best_outflow_group(groups, bill)
        if not g:
            continue
        cadence = infer_cadence(g.dates)
        if cadence != "monthly" and len(_monthly_payment_days(g.dates)) < MIN_MONTH_SAMPLES:
            continue
        day, samples, conf = infer_monthly_payment_day(g.dates)
        if day is None:
            continue
        if bill.day == day:
            continue
        hints.append(
            f"Bill «{bill.desc}»: day {bill.day} → {day} "
            f"({samples} months of debits, {conf:.0%} agreement)."
        )
        bill.day = day

    for s in data.streams.values():
        if s.override.schedule_locked:
            continue
        if s.role != "bill" or s.override.cadence == "weekly":
            continue
        if s.frequency not in ("monthly", "unknown") and s.override.cadence != "monthly":
            continue
        pseudo = ManualBill(id="", desc=s.merchant_name or s.description, amt=s.amount, day=1)
        g = _best_outflow_group(groups, pseudo)
        if not g:
            continue
        day, samples, conf = infer_monthly_payment_day(g.dates)
        if day is None:
            continue
        anchor = s.override.next_date or s.next_date or s.last_date
        if anchor and anchor.day == day:
            continue
        nd = _next_monthly_on_day(today, day)
        s.override.next_date = nd
        if s.override.cadence is None and s.frequency == "unknown":
            s.override.cadence = "monthly"
        hints.append(
            f"Stream «{s.merchant_name or s.description}»: scheduled on day {day} "
            f"({samples} months, {conf:.0%})."
        )

    return data, hints