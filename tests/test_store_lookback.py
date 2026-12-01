from app.models import AppData, PlaidItemRecord
from app.store import normalize_app_data


def test_normalize_bumps_lookback_to_730_and_clears_cursors():
    data = AppData(
        transactions_lookback_days=365,
        plaid_transactions_cursor="cursor-legacy",
        plaid_items=[
            PlaidItemRecord(
                item_id="i1",
                access_token_enc="x",
                plaid_transactions_cursor="cursor-item",
            )
        ],
    )
    out = normalize_app_data(data)
    assert out.transactions_lookback_days == 730
    assert out.plaid_transactions_cursor is None
    assert out.plaid_items[0].plaid_transactions_cursor is None