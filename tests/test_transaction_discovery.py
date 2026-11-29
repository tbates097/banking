from datetime import date, timedelta

from app.models import TransactionSnapshot
from app.transaction_discovery import group_merchants, infer_cadence


def _tx(d: date, amt: float, merchant: str, tid: str) -> TransactionSnapshot:
    return TransactionSnapshot(
        transaction_id=tid,
        date=d.isoformat(),
        amount=amt,
        merchant_name=merchant,
        name=merchant,
    )


def test_infer_cadence_biweekly():
    base = date(2025, 1, 3)
    dates = [base + timedelta(days=14 * i) for i in range(5)]
    assert infer_cadence(dates) == "biweekly"


def test_infer_cadence_monthly():
    dates = [date(2025, m, 5) for m in range(1, 6)]
    assert infer_cadence(dates) == "monthly"


def test_group_merchants_outflow():
    today = date.today()
    txs = [
        _tx(today - timedelta(days=30), 50, "Electric Co", "a1"),
        _tx(today - timedelta(days=60), 50, "Electric Co", "a2"),
        _tx(today - timedelta(days=90), 50, "Electric Co", "a3"),
    ]
    groups = group_merchants(txs, today - timedelta(days=120))
    out = [g for g in groups if g.direction == "outflow"]
    assert len(out) == 1
    assert out[0].norm == "electric co"
    assert len(out[0].dates) == 3