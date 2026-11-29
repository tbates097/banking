from datetime import date

from app.models import AppData, TransactionSnapshot
from app.transaction_discovery import (
    review_window_dates,
    transaction_review_items,
)


def test_review_window_includes_previous_month():
    today = date(2025, 3, 15)
    start, end = review_window_dates(today)
    assert start == date(2025, 2, 1)
    assert end == today


def test_checking_transactions_keeps_missing_account_id():
    data = AppData(
        checking_account_id="chk1",
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="t1",
                date="2025-06-01",
                amount=10.0,
                name="Test",
                account_id=None,
            )
        ],
    )
    from app.transaction_discovery import checking_transactions

    assert len(checking_transactions(data)) == 1


def test_transaction_review_lists_checking_in_window():
    today = date.today()
    if today.month == 1:
        in_window = today.replace(day=10).isoformat()
    else:
        in_window = today.replace(day=min(10, 28)).isoformat()
    data = AppData(
        checking_account_id="chk1",
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="t1",
                date=in_window,
                amount=50.0,
                merchant_name="Utility Co",
                name="Utility",
                account_id="chk1",
            ),
            TransactionSnapshot(
                transaction_id="t2",
                date="1999-01-01",
                amount=99.0,
                merchant_name="Old",
                account_id="chk1",
            ),
        ],
    )
    rows = transaction_review_items(data)
    assert len(rows) == 1
    assert rows[0]["display_name"] == "Utility Co"
    assert rows[0]["needs_review"] is True