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


def test_refresh_does_not_update_manual_bill_day():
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
    assert data.manual_bills[0].day == 6
    assert not any("Pennymac" in h or "Bill" in h for h in hints)


def test_manual_bill_day_locked_skips_inference():
    months = [date(2025, m, 1) for m in (8, 9, 10, 11)]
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
            ManualBill(id="m1", desc="Pennymac", amt=859.7, day=15, day_locked=True),
        ],
    )
    data.transaction_cache = txs
    data, hints = refresh_bill_days_from_transactions(data)
    assert data.manual_bills[0].day == 15
    assert not hints


def test_refresh_skips_schedule_locked_stream():
    from app.models import StreamOverride, StreamRecord

    months = [date(2025, m, 1) for m in (8, 9, 10, 11)]
    txs = [
        TransactionSnapshot(
            transaction_id=f"t{i}",
            date=dt.isoformat(),
            amount=15.0,
            merchant_name="NETFLIX",
            name="NETFLIX",
            account_id="chk",
        )
        for i, dt in enumerate(months)
    ]
    user_day = date(2025, 12, 20)
    data = AppData(
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
        streams={
            "s1": StreamRecord(
                stream_id="s1",
                direction="outflow",
                merchant_name="Netflix",
                description="NETFLIX",
                amount=15,
                frequency="monthly",
                role="bill",
                override=StreamOverride(
                    next_date=user_day,
                    cadence="monthly",
                    schedule_locked=True,
                ),
            )
        },
    )
    data.transaction_cache = txs
    data, _ = refresh_bill_days_from_transactions(data)
    assert data.streams["s1"].override.next_date == user_day