from datetime import date, timedelta

from app.income_infer import _next_payday_on_weekday
from app.models import AppData, StreamRecord
from app.income_infer import infer_income


def test_next_payday_on_weekday():
    anchor = date(2025, 1, 15)
    today = date(2025, 2, 1)
    nxt = _next_payday_on_weekday(anchor, today)
    assert (nxt - anchor).days % 14 == 0
    assert nxt >= today


def test_infer_paycheck_from_biweekly_stream():
    nd = date.today() - timedelta(days=7)
    data = AppData(
        income={"paycheck_amount": 0, "paycheck_next": None},
        streams={
            "s1": StreamRecord(
                stream_id="s1",
                direction="inflow",
                description="Employer",
                merchant_name="Employer",
                amount=2500,
                frequency="biweekly",
                next_date=nd,
                suggested_role="income",
                review_status="auto_suggested",
            )
        },
    )
    infer_income(data)
    assert data.income.paycheck_amount == 2500
    assert data.income.paycheck_next