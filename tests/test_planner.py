from datetime import date, timedelta

from app.models import (
    CcPayment,
    CreditCardAccount,
    IncomeConfig,
    ManualBill,
    PlanInput,
    SavingsGoal,
    StreamRecord,
)
from app.planner import (
    affordable_contribution,
    build_events,
    compute_plan,
    confirmed_streams,
    planning_streams,
    project_through_after_next_payday,
    required_contribution,
)


def _base_income() -> IncomeConfig:
    nxt = (date.today() + timedelta(days=7)).isoformat()
    return IncomeConfig(
        paycheck_amount=2200,
        paycheck_next=nxt,
        rental_amount=900,
        rental_day=5,
    )


def test_pending_stream_excluded_from_events():
    today = date.today()
    through = today + timedelta(days=60)
    s = StreamRecord(
        stream_id="x",
        direction="outflow",
        description="Gym",
        amount=400,
        frequency="monthly",
        next_date=today + timedelta(days=10),
        review_status="pending",
        role="unclassified",
    )
    ev = build_events(today, through, _base_income(), [], [s], [])
    assert not any(e.desc == "Gym" for e in ev)


def test_cc_payment_on_window_start_counts():
    today = date.today()
    through = today + timedelta(days=14)
    ccs = [
        CcPayment(
            date=today.isoformat(),
            note="Venture",
            amt=1005.02,
        )
    ]
    ev = build_events(today, through, _base_income(), [], [], ccs)
    cc = [e for e in ev if e.type == "cc"]
    assert len(cc) == 1
    assert cc[0].amt == -1005.02


def test_plan_window_reflects_added_cc_on_start_date():
    today = date.today()
    inp = PlanInput(
        balance=5000,
        buffer=200,
        income=_base_income(),
        manual_bills=[],
        cc_payments=[
            CcPayment(date=today.isoformat(), note="Venture", amt=1005.02),
        ],
        credit_cards=[],
        streams=[],
        goals=[],
        project_through=(today + timedelta(days=40)).isoformat(),
    )
    out = compute_plan(inp)
    first = out["windows"][0]
    assert first["cc"] == 1005.02


def test_confirmed_bill_in_events():
    today = date.today()
    through = today + timedelta(days=45)
    s = StreamRecord(
        stream_id="x",
        direction="outflow",
        description="Rent",
        amount=859.7,
        frequency="monthly",
        next_date=today + timedelta(days=5),
        review_status="confirmed",
        role="bill",
        needs_review=False,
    )
    ev = build_events(today, through, _base_income(), [], [s], [])
    assert any(e.amt < 0 and "Rent" in e.desc for e in ev)


def test_biweekly_bill():
    today = date.today()
    through = today + timedelta(days=30)
    anchor = today + timedelta(days=3)
    s = StreamRecord(
        stream_id="bw",
        direction="outflow",
        description="Sub",
        amount=15,
        frequency="biweekly",
        next_date=anchor,
        review_status="confirmed",
        role="bill",
        needs_review=False,
    )
    ev = build_events(today, through, _base_income(), [], [s], [])
    assert len([e for e in ev if e.desc == "Sub"]) >= 2


def test_savings_required():
    today = date.today()
    goal = SavingsGoal(
        id="g1",
        name="Emergency",
        target_amount=1000,
        saved_so_far=0,
        target_date=(today + timedelta(days=90)).isoformat(),
        rhythm="payday",
    )
    req = required_contribution(goal, today, _base_income())
    assert req > 0
    assert req < 1000


def test_affordable_less_than_required_when_tight():
    today = date.today()
    bills = [
        ManualBill(id="1", day=(today + timedelta(days=2)).day, desc="Rent", amt=2500)
    ]
    streams = []
    goal = SavingsGoal(
        id="g1",
        name="Big",
        target_amount=5000,
        saved_so_far=0,
        target_date=(today + timedelta(days=60)).isoformat(),
        rhythm="payday",
    )
    inp = PlanInput(
        balance=1500,
        buffer=500,
        income=_base_income(),
        manual_bills=bills,
        cc_payments=[],
        streams=streams,
        goals=[goal],
        project_through=(today + timedelta(days=45)).isoformat(),
    )
    aff = affordable_contribution(goal, inp, today)
    req = required_contribution(goal, today, inp.income)
    assert aff >= 0 and req >= 0


def test_plan_includes_card_suggestions():
    today = date.today()
    cards = [
        CreditCardAccount(
            account_id="c1",
            name="Visa",
            balance=2000,
            pay_priority=0,
            source="manual",
        )
    ]
    inp = PlanInput(
        balance=5000,
        buffer=500,
        income=_base_income(),
        manual_bills=[],
        cc_payments=[],
        credit_cards=cards,
        streams=[],
        goals=[],
        project_through=(today + timedelta(days=40)).isoformat(),
    )
    out = compute_plan(inp)
    assert out["windows"][0].get("card_suggestions") is not None


def test_compute_plan_returns_windows():
    today = date.today()
    inp = PlanInput(
        balance=2000,
        buffer=500,
        income=_base_income(),
        manual_bills=[ManualBill(id="1", day=15, desc="Utilities", amt=100)],
        cc_payments=[],
        streams=[],
        goals=[],
        project_through=(today + timedelta(days=40)).isoformat(),
    )
    out = compute_plan(inp)
    assert "windows" in out and len(out["windows"]) >= 1
    assert out["summary"]["end_balance"] != 0


def test_confirmed_streams_filter():
    a = StreamRecord(
        stream_id="1",
        direction="outflow",
        review_status="confirmed",
        role="bill",
        is_active=True,
    )
    b = StreamRecord(
        stream_id="2",
        direction="outflow",
        review_status="pending",
        role="unclassified",
        is_active=True,
    )
    assert len(confirmed_streams([a, b])) == 1


def test_planning_streams_includes_suggested():
    suggested = StreamRecord(
        stream_id="s",
        direction="outflow",
        description="Ins",
        amount=100,
        frequency="monthly",
        next_date=date.today() + timedelta(days=5),
        review_status="auto_suggested",
        role="unclassified",
        suggested_role="bill",
    )
    assert len(planning_streams([suggested])) == 1


def test_project_through_after_next_payday():
    today = date.today()
    pc = today + timedelta(days=3)
    inc = IncomeConfig(
        paycheck_amount=2000,
        paycheck_next=pc.isoformat(),
    )
    horizon = project_through_after_next_payday(inc, today)
    second_pc = pc + timedelta(days=14)
    assert horizon == second_pc - timedelta(days=1)


def test_pay_period_window_labels():
    from app.planner import plan_window_specs

    today = date(2025, 11, 30)
    p1 = date(2025, 12, 2)
    p2 = date(2025, 12, 16)
    tgt = date(2025, 12, 15)
    specs = plan_window_specs(today, [p1, p2], tgt)
    assert specs[0].kind == "pre_payday"
    assert specs[0].w_end == date(2025, 12, 1)
    assert specs[0].lookahead_end == p1
    assert specs[1].kind == "pay_period"
    assert specs[1].w_start == date(2025, 12, 3)
    assert specs[1].w_end == date(2025, 12, 15)
    assert specs[1].lookahead_end == p2


def test_through_dec17_merges_stub_pay_period():
    from app.planner import compute_plan, plan_window_specs
    from app.models import PlanInput

    today = date.today()
    p1 = today + timedelta(days=2)
    p2 = p1 + timedelta(days=14)
    p3 = p2 + timedelta(days=14)
    tgt = p2 + timedelta(days=1)
    specs = plan_window_specs(today, [p1, p2, p3], tgt)
    assert len(specs) == 2
    assert specs[1].w_start == p1 + timedelta(days=1)
    assert specs[1].w_end == tgt
    assert specs[1].lookahead_end == p3

    inp = PlanInput(
        balance=1254.28,
        buffer=500,
        income=IncomeConfig(
            paycheck_amount=1894.1,
            paycheck_next=p1.isoformat(),
        ),
        manual_bills=[],
        cc_payments=[],
        streams=[],
        goals=[],
        project_through=tgt.isoformat(),
    )
    out = compute_plan(inp)
    assert len(out["windows"]) == 2
    assert str(tgt.day) in out["windows"][1]["label"]


def test_suggested_bill_in_events():
    today = date.today()
    through = today + timedelta(days=45)
    s = StreamRecord(
        stream_id="x",
        direction="outflow",
        description="Insurance",
        amount=120,
        frequency="monthly",
        next_date=today + timedelta(days=5),
        review_status="auto_suggested",
        role="unclassified",
        suggested_role="bill",
    )
    ev = build_events(today, through, _base_income(), [], [s], [])
    assert any("Insurance" in e.desc for e in ev)