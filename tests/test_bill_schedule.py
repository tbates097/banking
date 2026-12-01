from datetime import date, timedelta

from app.bill_schedule import (
    bill_matches_merchant,
    infer_monthly_payment_day,
    refresh_bill_days_from_transactions,
)
from app.models import AppData, ManualBill, TransactionSnapshot


def test_bill_matches_pennymac():
    b = ManualBill(id="1", desc="Pennymac", amt=859.7, day=6)
    assert bill_matches_merchant(b, "pennymac loan", "PENNYMAC MTG")


def test_infer_monthly_day_mode():
    dates = [
        date(2025, 9, 1),
        date(2025, 10, 1),
        date(2025, 11, 1),
        date(2025, 8, 1),
    ]
    day, n, conf = infer_monthly_payment_day(dates)
    assert day == 1
    assert n == 4
    assert conf >= 0.75


def test_refresh_updates_manual_bill_day():
    months = [
        date(2025, 8, 1),
        date(2025, 9, 1),
        date(2025, 10, 1),
        date(2025, 11, 1),
    ]
    txs = [
        TransactionSnapshot(
            transaction_id=f"t{i}",
            date=dt.isoformat(),
            amount=860.0,
            merchant_name="PENNYMAC",
            name="PENNYMAC",
            account_id="chk",
        )
        for i, dt in enumerate(months)
    ]
    data = AppData(
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
        manual_bills=[
            ManualBill(id="m1", desc="Pennymac", amt=859.7, day=6),
        ],
    )
    data.transaction_cache = txs
    data, hints = refresh_bill_days_from_transactions(data)
    assert data.manual_bills[0].day == 1
    assert hints