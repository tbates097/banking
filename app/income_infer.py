from __future__ import annotations

from datetime import date, timedelta

from app.models import AppData, StreamRecord
from app.stream_review import normalize_merchant


def _next_payday_on_weekday(anchor: date, today: date) -> date:
    """Next biweekly payday on the same weekday as anchor, on or after today."""
    d = anchor
    while d < today:
        d = d + timedelta(days=14)
    return d


def _apply_from_confirmed_streams(data: AppData) -> None:
    for s in data.streams.values():
        if not s.user_confirmed or s.review_status != "confirmed" or s.role != "income":
            continue
        amt = s.override.amount if s.override.amount is not None else s.amount
        nd = s.override.next_date or s.next_date
        if s.frequency == "monthly" and nd:
            if not data.income.income_locked:
                data.income.rental_amount = amt
                data.income.rental_day = nd.day
        elif s.frequency == "biweekly" and nd:
            if not data.income.income_locked:
                data.income.paycheck_amount = amt
                pc = _next_payday_on_weekday(nd, date.today())
                data.income.paycheck_next = pc.isoformat()


def _best_stream_candidate(
    streams: list[StreamRecord],
    frequency: str,
    exclude_norm: set[str],
) -> StreamRecord | None:
    cands = []
    for s in streams:
        if s.direction != "inflow" or not s.is_active:
            continue
        if s.role in ("not_recurring", "ignored"):
            continue
        freq = s.override.cadence or s.frequency
        if freq != frequency:
            continue
        norm = normalize_merchant(s.merchant_name or s.description)
        if norm in exclude_norm:
            continue
        if (
            s.user_confirmed
            and s.review_status == "confirmed"
            and s.role == "income"
        ):
            cands.append((s.amount, 2, s))
        elif s.suggested_role == "income" or s.role == "income":
            cands.append((s.amount, 1, s))
        elif frequency == "biweekly" and s.amount >= 500:
            cands.append((s.amount, 0, s))
        elif frequency == "monthly":
            cands.append((s.amount, 0, s))
    if not cands:
        return None
    cands.sort(key=lambda x: (-x[0], -x[1]))
    return cands[0][2]


def infer_income(data: AppData) -> AppData:
    if data.income.income_locked:
        return data
    _apply_from_confirmed_streams(data)

    paycheck_set = bool(
        data.income.paycheck_amount and data.income.paycheck_next
    )
    rental_set = bool(data.income.rental_amount and data.income.rental_day)

    streams = list(data.streams.values())

    if not paycheck_set:
        pc = _best_stream_candidate(streams, "biweekly", set())
        if pc:
            amt = pc.override.amount if pc.override.amount is not None else pc.amount
            nd = pc.override.next_date or pc.next_date or pc.last_date
            if nd and amt:
                data.income.paycheck_amount = amt
                data.income.paycheck_next = _next_payday_on_weekday(
                    nd, date.today()
                ).isoformat()

    exclude: set[str] = set()
    if data.income.paycheck_amount:
        for s in streams:
            if s.frequency == "biweekly" and abs(s.amount - data.income.paycheck_amount) < 1:
                exclude.add(normalize_merchant(s.merchant_name or s.description))

    if not rental_set:
        rental = _best_stream_candidate(streams, "monthly", exclude)
        if rental:
            amt = rental.override.amount if rental.override.amount is not None else rental.amount
            nd = rental.override.next_date or rental.next_date or rental.last_date
            if nd and amt:
                data.income.rental_amount = amt
                data.income.rental_day = nd.day

    return data