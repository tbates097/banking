from datetime import date, timedelta

from app.models import IncomeConfig, ManualBill, PlanInput
from app.planner import compute_plan


def test_bill_grace_lowers_safe_to_spend():
    today = date.today()
    pc_next = (today + timedelta(days=10)).isoformat()
    # Bill on day 5 of next month within grace after first window
    bill_day = min(28, (today + timedelta(days=12)).day)
    inp = PlanInput(
        balance=2000,
        buffer=200,
        bill_grace_days=5,
        income=IncomeConfig(paycheck_amount=2000, paycheck_next=pc_next, rental_amount=0),
        manual_bills=[ManualBill(id="1", day=bill_day, desc="Big bill", amt=1500)],
        cc_payments=[],
        streams=[],
        goals=[],
        project_through=(today + timedelta(days=45)).isoformat(),
    )
    out_no_grace = compute_plan(
        inp.model_copy(update={"bill_grace_days": 0})
    )
    out_grace = compute_plan(inp)
    safe0 = out_no_grace["windows"][0]["safe_to_spend"]
    safe1 = out_grace["windows"][0]["safe_to_spend"]
    assert safe1 <= safe0