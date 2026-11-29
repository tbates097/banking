from app.models import AppData
from app.onboarding import reset_bill_setup
from app.stream_review import merge_stream, plaid_stream_to_record
from app.transaction_discovery import transaction_review_window


def test_heuristics_off_during_setup():
    incoming = plaid_stream_to_record(
        {
            "stream_id": "n1",
            "merchant_name": "Netflix",
            "description": "NETFLIX",
            "frequency": "monthly",
            "personal_finance_category": {"detailed": "ENTERTAINMENT/MUSIC_AND_VIDEO"},
            "last_amount": {"amount": 20},
            "average_amount": {"amount": 20},
            "last_date": "2025-01-01",
            "predicted_next_date": "2025-02-01",
            "is_active": True,
            "status": "MATURE",
        },
        "outflow",
    )
    merged = merge_stream(None, incoming, [], heuristics_enabled=False)
    assert merged.suggested_role is None
    assert merged.review_status == "pending"
    assert merged.needs_review is True


def test_setup_window_uses_lookback():
    data = AppData(bill_setup_complete=False, transactions_lookback_days=365)
    start, end = transaction_review_window(data)
    assert (end - start).days >= 360


def test_reset_clears_merchant_roles():
    data = AppData(
        merchant_roles={"netflix": "bill"},
        bill_setup_complete=True,
    )
    reset_bill_setup(data)
    assert data.bill_setup_complete is False
    assert data.merchant_roles == {}