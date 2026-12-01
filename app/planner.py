from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

from app.credit_cards import allocate_card_suggestions
from app.models import (
    AppData,
    CcPayment,
    IncomeConfig,
    ManualBill,
    PlanInput,
    SavingsGoal,
    StreamRecord,
)

EventType = Literal[
    "paycheck",
    "rental",
    "bill",
    "cc",
    "savings",
    "income_stream",
]


@dataclass
class Event:
    date: date
    desc: str
    amt: float
    type: EventType


def parse_date(s: str) -> date:
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def fmt_short(d: date) -> str:
    return d.strftime("%b ") + str(d.day)


def add_days(d: date, n: int) -> date:
    return d + timedelta(days=n)


def confirmed_streams(streams: list[StreamRecord]) -> list[StreamRecord]:
    out = []
    for s in streams:
        if s.review_status != "confirmed":
            continue
        if s.role == "bill" and s.is_active:
            out.append(s)
        elif s.role == "income" and s.is_active:
            out.append(s)
    return out


def stream_effective_role(s: StreamRecord) -> str | None:
    if s.role in ("bill", "income"):
        return s.role
    if s.suggested_role in ("bill", "income"):
        return s.suggested_role
    return None


def planning_streams(
    streams: list[StreamRecord],
    *,
    include_suggested: bool = True,
    setup_complete: bool = True,
) -> list[StreamRecord]:
    out: list[StreamRecord] = []
    for s in streams:
        if not s.is_active:
            continue
        if s.role in ("not_recurring", "ignored"):
            continue
        if s.review_status == "confirmed" and s.role in ("bill", "income"):
            if not setup_complete and not s.user_confirmed:
                continue
            out.append(s)
            continue
        if not include_suggested:
            continue
        if s.review_status not in ("pending", "auto_suggested"):
            continue
        eff = stream_effective_role(s)
        if eff in ("bill", "income"):
            out.append(s)
    return out


def count_suggested_in_plan(streams: list[StreamRecord]) -> int:
    n = 0
    for s in streams:
        if s.review_status == "confirmed":
            continue
        if stream_effective_role(s) in ("bill", "income"):
            n += 1
    return n


@dataclass
class _PlanWindowSpec:
    w_start: date
    w_end: date
    lookahead_end: date
    kind: Literal["pre_payday", "pay_period", "tail"]
    payday_anchor: date | None = None
    next_payday: date | None = None


def plan_window_specs(
    today: date,
    payday_dates: list[date],
    tgt: date,
) -> list[_PlanWindowSpec]:
    specs: list[_PlanWindowSpec] = []
    if not payday_dates:
        specs.append(
            _PlanWindowSpec(
                w_start=today,
                w_end=tgt,
                lookahead_end=tgt,
                kind="tail",
            )
        )
        return specs

    paydays_in_plan = [p for p in payday_dates if p <= tgt]
    if not paydays_in_plan:
        paydays_in_plan = [payday_dates[0]]

    first_pc = paydays_in_plan[0]
    if first_pc > today:
        specs.append(
            _PlanWindowSpec(
                w_start=today,
                w_end=add_days(first_pc, -1),
                lookahead_end=first_pc,
                kind="pre_payday",
                payday_anchor=first_pc,
            )
        )

    for i, pc in enumerate(paydays_in_plan):
        next_pc = (
            paydays_in_plan[i + 1]
            if i + 1 < len(paydays_in_plan)
            else add_days(pc, 14)
        )
        period_start = add_days(pc, 1)
        period_end = add_days(next_pc, -1)
        if period_start > tgt:
            continue
        period_end = min(period_end, tgt)
        if period_end < period_start:
            continue
        stub_days = (period_end - period_start).days + 1
        if (
            specs
            and specs[-1].kind == "pay_period"
            and stub_days <= 2
            and period_end == tgt
        ):
            prev = specs[-1]
            prev.w_end = period_end
            prev.lookahead_end = next_pc
            prev.next_payday = next_pc
            continue
        specs.append(
            _PlanWindowSpec(
                w_start=period_start,
                w_end=period_end,
                lookahead_end=next_pc,
                kind="pay_period",
                payday_anchor=pc,
                next_payday=next_pc,
            )
        )

    specs = _extend_last_period_through(tgt, paydays_in_plan, specs)

    if not specs:
        specs.append(
            _PlanWindowSpec(
                w_start=today,
                w_end=tgt,
                lookahead_end=tgt,
                kind="tail",
            )
        )
    return specs


def _extend_last_period_through(
    tgt: date,
    paydays_in_plan: list[date],
    specs: list[_PlanWindowSpec],
) -> list[_PlanWindowSpec]:
    """When Through lands on/after a payday inside the gap, extend prior period to tgt."""
    if not specs or specs[-1].kind != "pay_period":
        return specs
    last = specs[-1]
    if last.w_end >= tgt:
        return specs
    for p in paydays_in_plan:
        if last.w_end < p <= tgt and add_days(p, 1) > tgt:
            last.w_end = tgt
            nxt = add_days(p, 14)
            last.lookahead_end = nxt
            last.next_payday = nxt
            break
    return specs


def project_through_after_next_payday(
    income: IncomeConfig, today: date | None = None
) -> date:
    """Default plan horizon: last day of the first full pay period (day before second payday)."""
    today = today or date.today()
    if not income.paycheck_next:
        return add_days(today, 15)
    pc = parse_date(income.paycheck_next)
    while pc < today:
        pc = add_days(pc, 14)
    second_pc = add_days(pc, 14)
    return add_days(second_pc, -1)


def plan_input_from_app(data: AppData) -> PlanInput:
    horizon = data.project_through
    if not horizon:
        horizon = project_through_after_next_payday(data.income).isoformat()
    return PlanInput(
        balance=data.balance,
        buffer=data.buffer,
        bill_grace_days=max(0, data.bill_grace_days),
        income=data.income,
        manual_bills=data.manual_bills,
        cc_payments=data.cc_payments,
        credit_cards=data.credit_cards,
        streams=list(data.streams.values()),
        goals=data.goals,
        project_through=horizon,
        bill_setup_complete=data.bill_setup_complete,
    )


def stream_amount(s: StreamRecord) -> float:
    if s.override.amount is not None:
        return abs(s.override.amount)
    return abs(s.amount)


def stream_cadence(s: StreamRecord) -> str:
    if s.override.cadence:
        return s.override.cadence
    return s.frequency


def _next_monthly(from_d: date, day: int) -> date:
    d = date(from_d.year, from_d.month, min(day, 28))
    if d <= from_d:
        if from_d.month == 12:
            d = date(from_d.year + 1, 1, min(day, 28))
        else:
            d = date(from_d.year, from_d.month + 1, min(day, 28))
    return d


def _advance_semi_monthly(d: date) -> date:
    if d.day <= 15:
        last = date(d.year, d.month, 15)
        if d < last:
            return last
    if d.month == 12:
        return date(d.year + 1, 1, 1)
    return date(d.year, d.month + 1, 1)


def iter_cadence(
    start: date, through: date, cadence: str, anchor: date | None = None
) -> list[date]:
    dates: list[date] = []
    if cadence == "monthly":
        day = anchor.day if anchor else start.day
        cur = _next_monthly(start, day)
        while cur <= through:
            if cur > start:
                dates.append(cur)
            if cur.month == 12:
                cur = date(cur.year + 1, 1, min(day, 28))
            else:
                cur = date(cur.year, cur.month + 1, min(day, 28))
    elif cadence == "weekly":
        cur = anchor or start
        if cur <= start:
            cur = add_days(start, 1)
        while cur <= through:
            dates.append(cur)
            cur = add_days(cur, 7)
    elif cadence == "biweekly":
        cur = anchor or start
        while cur <= start:
            cur = add_days(cur, 14)
        while cur <= through:
            dates.append(cur)
            cur = add_days(cur, 14)
    elif cadence == "semi_monthly":
        cur = anchor or _advance_semi_monthly(start)
        if cur <= start:
            cur = _advance_semi_monthly(cur)
        while cur <= through:
            dates.append(cur)
            cur = _advance_semi_monthly(cur)
    elif cadence == "annually":
        ad = anchor or start
        cur = date(start.year, ad.month, ad.day)
        if cur <= start:
            cur = date(start.year + 1, ad.month, ad.day)
        while cur <= through:
            dates.append(cur)
            cur = date(cur.year + 1, ad.month, ad.day)
    return dates


def build_events(
    from_date: date,
    through_date: date,
    income: IncomeConfig,
    manual_bills: list[ManualBill],
    streams: list[StreamRecord],
    ccs: list[CcPayment],
    savings_events: list[Event] | None = None,
) -> list[Event]:
    events: list[Event] = []
    pc_next = (
        parse_date(income.paycheck_next) if income.paycheck_next else None
    )

    if pc_next and income.paycheck_amount:
        pd = pc_next
        while pd <= through_date:
            if pd > from_date:
                events.append(
                    Event(
                        pd,
                        "Paycheck",
                        income.paycheck_amount,
                        "paycheck",
                    )
                )
            pd = add_days(pd, 14)

    if income.rental_amount and income.rental_day:
        rs = _next_monthly(from_date, income.rental_day)
        while rs <= through_date:
            events.append(
                Event(rs, "Rental income", income.rental_amount, "rental")
            )
            if rs.month == 12:
                rs = date(rs.year + 1, 1, min(income.rental_day, 28))
            else:
                rs = date(rs.year, rs.month + 1, min(income.rental_day, 28))

    for b in manual_bills:
        if not b.amt:
            continue
        bd = _next_monthly(from_date, b.day)
        while bd <= through_date:
            events.append(Event(bd, b.desc, -abs(b.amt), "bill"))
            if bd.month == 12:
                bd = date(bd.year + 1, 1, min(b.day, 28))
            else:
                bd = date(bd.year, bd.month + 1, min(b.day, 28))

    for s in streams:
        eff = (
            s.role
            if s.role in ("bill", "income")
            else (
                s.suggested_role
                if s.suggested_role in ("bill", "income")
                else None
            )
        )
        if eff not in ("bill", "income"):
            continue
        amt = stream_amount(s)
        if not amt:
            continue
        cadence = stream_cadence(s)
        if cadence == "unknown":
            continue
        anchor = s.override.next_date or s.next_date or s.last_date
        if not anchor:
            continue
        label = s.merchant_name or s.description or "Recurring"
        if eff == "bill":
            for d in iter_cadence(from_date, through_date, cadence, anchor):
                events.append(Event(d, label, -amt, "bill"))
        elif eff == "income":
            for d in iter_cadence(from_date, through_date, cadence, anchor):
                events.append(
                    Event(d, label, amt, "income_stream")
                )

    for p in ccs:
        if not p.amt or not p.date:
            continue
        pd2 = parse_date(p.date)
        if from_date <= pd2 <= through_date:
            events.append(
                Event(pd2, p.note or "CC payment", -abs(p.amt), "cc")
            )

    if savings_events:
        for e in savings_events:
            if e.date > from_date and e.date <= through_date:
                events.append(e)

    events.sort(key=lambda e: (e.date, 0 if e.amt > 0 else 1))
    return events


def gen_savings_events(
    goal: SavingsGoal,
    from_date: date,
    through_date: date,
    income: IncomeConfig,
    per_transfer: float,
) -> list[Event]:
    if per_transfer <= 0 or not goal.active:
        return []
    events: list[Event] = []
    target = parse_date(goal.target_date)
    if goal.rhythm == "payday":
        pc = parse_date(income.paycheck_next) if income.paycheck_next else None
        if not pc:
            return []
        d = pc
        while d <= through_date and d <= target:
            if d > from_date:
                events.append(
                    Event(
                        d,
                        f"Savings: {goal.name}",
                        -per_transfer,
                        "savings",
                    )
                )
            d = add_days(d, 14)
    else:
        d = _next_monthly(from_date, goal.monthly_day)
        while d <= through_date and d <= target:
            events.append(
                Event(
                    d,
                    f"Savings: {goal.name}",
                    -per_transfer,
                    "savings",
                )
            )
            if d.month == 12:
                d = date(d.year + 1, 1, min(goal.monthly_day, 28))
            else:
                d = date(d.year, d.month + 1, min(goal.monthly_day, 28))
    return events


def count_transfers(goal: SavingsGoal, from_date: date, end: date, income: IncomeConfig) -> int:
  ev = gen_savings_events(goal, from_date, end, income, 1.0)
  return len(ev)


def required_contribution(goal: SavingsGoal, today: date, income: IncomeConfig) -> float:
    remaining = max(0.0, goal.target_amount - goal.saved_so_far)
    if remaining <= 0:
        return 0.0
    target = parse_date(goal.target_date)
    if target <= today:
        return remaining
    n = count_transfers(goal, today, target, income)
    if n <= 0:
        return remaining
    return remaining / n


def min_balance_in_range(
    start_bal: float,
    from_date: date,
    through_date: date,
    income: IncomeConfig,
    manual_bills: list[ManualBill],
    streams: list[StreamRecord],
    ccs: list[CcPayment],
    savings_events: list[Event],
) -> tuple[float, float]:
    events = build_events(
        from_date,
        through_date,
        income,
        manual_bills,
        streams,
        ccs,
        savings_events,
    )
    bal = start_bal
    mn = start_bal
    for e in events:
        bal += e.amt
        mn = min(mn, bal)
    return mn, bal


def affordable_contribution(
    goal: SavingsGoal,
    inp: PlanInput,
    today: date,
) -> float:
    if goal.target_amount <= goal.saved_so_far:
        return 0.0
    target = parse_date(goal.target_date)
    far = add_days(max(target, parse_date(inp.project_through)), 42)
    streams = planning_streams(
        inp.streams,
        include_suggested=inp.bill_setup_complete,
        setup_complete=inp.bill_setup_complete,
    )

    other_savings: list[Event] = []
    for g in inp.goals:
        if g.id == goal.id or not g.active or not g.planned_contribution:
            continue
        other_savings.extend(
            gen_savings_events(
                g, today, far, inp.income, g.planned_contribution
            )
        )

    def ok(per: float) -> bool:
        se = gen_savings_events(goal, today, far, inp.income, per)
        mn, _ = min_balance_in_range(
            inp.balance,
            today,
            far,
            inp.income,
            inp.manual_bills,
            streams,
            inp.cc_payments,
            se + other_savings,
        )
        return mn >= inp.buffer

    lo, hi = 0.0, max(inp.balance, goal.target_amount)
    if not ok(0.0):
        return 0.0
    for _ in range(40):
        if hi - lo < 0.01:
            break
        mid = (lo + hi) / 2
        if ok(mid):
            lo = mid
        else:
            hi = mid
    return round(lo, 2)


def project_at_affordable(
    goal: SavingsGoal, today: date, income: IncomeConfig, per: float
) -> date | None:
    saved = goal.saved_so_far
    target = parse_date(goal.target_date)
    d = today
    while saved < goal.target_amount and d <= add_days(target, 365 * 5):
        transfers = gen_savings_events(goal, d, add_days(d, 1), income, per)
        if not transfers:
            return None
        for _ in transfers:
            saved += per
            if saved >= goal.target_amount:
                return transfers[0].date
        d = add_days(d, 1)
    return target if saved >= goal.target_amount else None


def compute_plan(inp: PlanInput) -> dict[str, Any]:
    today = date.today()
    tgt = parse_date(inp.project_through)
    if tgt <= today:
        raise ValueError("project_through must be in the future")

    streams = planning_streams(
        inp.streams,
        include_suggested=inp.bill_setup_complete,
        setup_complete=inp.bill_setup_complete,
    )
    suggested_count = count_suggested_in_plan(inp.streams) if inp.bill_setup_complete else 0
    far_out = add_days(tgt, 42)
    pc_next = (
        parse_date(inp.income.paycheck_next)
        if inp.income.paycheck_next
        else today
    )

    payday_dates: list[date] = []
    ppd = pc_next
    while ppd <= far_out:
        if ppd > today:
            payday_dates.append(ppd)
        ppd = add_days(ppd, 14)

    savings_events: list[Event] = []
    goal_metrics: list[dict[str, Any]] = []
    for g in inp.goals:
        if not g.active:
            continue
        req = required_contribution(g, today, inp.income)
        aff = affordable_contribution(g, inp, today)
        suggested = min(req, aff) if req > 0 else aff
        planned = g.planned_contribution if g.planned_contribution is not None else suggested
        if planned and planned > 0:
            savings_events.extend(
                gen_savings_events(g, today, far_out, inp.income, planned)
            )
        finish_at_aff = None
        gap = max(0.0, req - aff)
        if gap > 0.01 and aff > 0:
            finish_at_aff = project_at_affordable(g, today, inp.income, aff)
        goal_metrics.append(
            {
                "id": g.id,
                "name": g.name,
                "required": round(req, 2),
                "affordable": round(aff, 2),
                "suggested": round(suggested, 2),
                "planned": round(planned or 0, 2),
                "gap": round(gap, 2),
                "finish_at_affordable": (
                    finish_at_aff.isoformat() if finish_at_aff else None
                ),
            }
        )

    window_specs = plan_window_specs(today, payday_dates, tgt)

    plan_through = add_days(tgt, max(0, inp.bill_grace_days))
    tgt_events = build_events(
        today,
        plan_through,
        inp.income,
        inp.manual_bills,
        streams,
        inp.cc_payments,
        savings_events,
    )
    run_bal = inp.balance
    min_bal = inp.balance
    tl_rows: list[dict[str, Any]] = []
    for e in tgt_events:
        run_bal += e.amt
        min_bal = min(min_bal, run_bal)
        tl_rows.append(
            {
                "date": e.date.isoformat(),
                "desc": e.desc,
                "amt": e.amt,
                "type": e.type,
                "bal_after": round(run_bal, 2),
            }
        )
    end_bal = run_bal
    total_cc = sum(abs(e.amt) for e in tgt_events if e.type == "cc")

    windows: list[dict[str, Any]] = []
    win_open = inp.balance
    for i, spec in enumerate(window_specs):
        w_start = spec.w_start
        w_end = spec.w_end
        lookahead_end = spec.lookahead_end
        la_through = add_days(lookahead_end, max(0, inp.bill_grace_days))
        la_events = build_events(
            w_start,
            la_through,
            inp.income,
            inp.manual_bills,
            streams,
            inp.cc_payments,
            savings_events,
        )
        la_bal = win_open
        la_min = win_open
        for e in la_events:
            la_bal += e.amt
            la_min = min(la_min, la_bal)
        safe = max(0.0, la_min - inp.buffer)

        window_events = build_events(
            w_start,
            w_end,
            inp.income,
            inp.manual_bills,
            streams,
            inp.cc_payments,
            savings_events,
        )
        income_total = sum(
            e.amt
            for e in window_events
            if e.type in ("paycheck", "rental", "income_stream")
        )
        bills_total = sum(
            abs(e.amt) for e in window_events if e.type == "bill"
        )
        cc_total = sum(abs(e.amt) for e in window_events if e.type == "cc")
        discretionary = max(0.0, safe - cc_total)
        sav_total = sum(
            abs(e.amt) for e in window_events if e.type == "savings"
        )
        w_end_bal = win_open
        for e in window_events:
            w_end_bal += e.amt

        if spec.kind == "pre_payday" and spec.payday_anchor:
            lbl = f"Before {fmt_short(spec.payday_anchor)} paycheck"
            if w_end >= today:
                lbl = f"Today – {fmt_short(w_end)}"
        elif spec.kind == "pay_period" and spec.next_payday:
            lbl = f"{fmt_short(w_start)} – {fmt_short(w_end)}"
        elif w_end > today:
            lbl = f"Today – {fmt_short(w_end)}"
        else:
            lbl = f"{fmt_short(w_start)} – {fmt_short(w_end)}"

        note = None
        if la_min < inp.buffer:
            note = {
                "kind": "danger",
                "text": f"Balance dips to ${la_min:,.2f} in lookahead — below buffer ${inp.buffer:,.2f}.",
            }
        elif cc_total > 0 and safe > cc_total:
            note = {
                "kind": "ok",
                "text": f"${safe - cc_total:,.2f} more available beyond planned CC this window.",
            }
        elif sav_total > 0 and safe > 0:
            note = {
                "kind": "info",
                "text": f"${safe:,.2f} safe after bills & planned savings this window.",
            }
        elif cc_total == 0 and safe > 0:
            note = {
                "kind": "info",
                "text": f"${safe:,.2f} available toward cards or savings this window.",
            }

        card_suggestions = allocate_card_suggestions(
            discretionary, inp.credit_cards
        )

        windows.append(
            {
                "label": lbl,
                "window_start": w_start.isoformat(),
                "window_end": w_end.isoformat(),
                "next_payday": (
                    spec.next_payday.isoformat() if spec.next_payday else None
                ),
                "is_payday": spec.kind == "pay_period",
                "safe_to_spend": round(safe, 2),
                "discretionary_for_cards": round(discretionary, 2),
                "opening": round(win_open, 2),
                "income": round(income_total, 2),
                "bills": round(bills_total, 2),
                "cc": round(cc_total, 2),
                "savings": round(sav_total, 2),
                "lookahead_min": round(la_min, 2),
                "note": note,
                "card_suggestions": card_suggestions,
            }
        )
        if spec.kind == "pre_payday" and spec.payday_anchor:
            roll = win_open
            for e in build_events(
                today,
                spec.payday_anchor,
                inp.income,
                inp.manual_bills,
                streams,
                inp.cc_payments,
                savings_events,
            ):
                roll += e.amt
            win_open = roll
        else:
            win_open = w_end_bal

    summary: dict[str, Any] = {
        "end_balance": round(end_bal, 2),
        "min_balance": round(min_bal, 2),
        "buffer": inp.buffer,
        "total_cc": round(total_cc, 2),
    }
    if suggested_count:
        summary["suggested_streams_in_plan"] = suggested_count
        summary["plan_note"] = (
            f"Plan includes {suggested_count} unconfirmed recurring "
            "item(s) — review merchants to refine."
        )

    return {
        "summary": summary,
        "windows": windows,
        "timeline": tl_rows,
        "goals": goal_metrics,
    }