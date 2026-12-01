from app.models import AppData, TransactionSnapshot
from app.onboarding import onboarding_status, reopen_bill_labels, reset_bill_setup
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
    data = AppData(bill_setup_complete=False, transactions_lookback_days=730)
    start, end = transaction_review_window(data)
    assert (end - start).days >= 360


def test_reopen_labels_keeps_transaction_cache():
    data = AppData(
        bill_setup_complete=True,
        merchant_roles={"netflix": "bill"},
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="t1",
                date="2025-10-01",
                amount=10,
                name="Test",
            )
        ],
        plaid_transactions_cursor="cursor-abc",
    )
    reopen_bill_labels(data)
    assert data.bill_setup_complete is False
    assert data.merchant_roles == {}
    assert len(data.transaction_cache) == 1
    assert data.plaid_transactions_cursor == "cursor-abc"


def test_onboarding_status_welcome_when_no_bank():
    st = onboarding_status(AppData())
    assert st["show_welcome"] is True
    assert st["current_step"] == "connect"
    assert st["progress"]["bank_linked"] is False


def test_dismiss_welcome_persists():
    from app.onboarding import dismiss_welcome

    data = AppData()
    dismiss_welcome(data)
    st = onboarding_status(data)
    assert st["show_welcome"] is False
    assert data.onboarding_progress.welcome_dismissed is True


def test_reset_clears_merchant_roles():
    data = AppData(
        merchant_roles={"netflix": "bill"},
        bill_setup_complete=True,
    )
    reset_bill_setup(data)
    assert data.bill_setup_complete is False
    assert data.merchant_roles == {}