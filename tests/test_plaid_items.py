from app.models import AppData, PlaidItemRecord, TransactionSnapshot
from app.plaid_items import (
    append_plaid_item,
    bank_linked,
    ensure_plaid_items,
    replace_plaid_items,
)
from app.store import normalize_app_data


def test_migrate_legacy_single_item():
    data = AppData(
        plaid_item_id="item-1",
        plaid_access_token_enc="cipher-abc",
        plaid_transactions_cursor="cur-1",
    )
    ensure_plaid_items(data)
    assert len(data.plaid_items) == 1
    assert data.plaid_items[0].item_id == "item-1"
    assert data.plaid_items[0].plaid_transactions_cursor == "cur-1"


def test_add_institution_keeps_existing_items():
    data = AppData(
        plaid_items=[
            PlaidItemRecord(item_id="sofi", access_token_enc="enc1", institution_name="SoFi"),
        ],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="t1",
                date="2025-10-01",
                amount=10,
                name="Rent",
            )
        ],
    )
    append_plaid_item(data, "plain-cap1", "cap1", institution_name="Capital One")
    assert len(data.plaid_items) == 2
    assert bank_linked(data)
    assert len(data.transaction_cache) == 1


def test_replace_clears_items_list():
    data = AppData(
        plaid_items=[
            PlaidItemRecord(item_id="old", access_token_enc="enc-old"),
            PlaidItemRecord(item_id="old2", access_token_enc="enc-old2"),
        ]
    )
    replace_plaid_items(data, "plain-new", "new-item", institution_name="New Bank")
    assert len(data.plaid_items) == 1
    assert data.plaid_items[0].item_id == "new-item"


def test_normalize_bootstraps_plaid_items():
    data = normalize_app_data(
        AppData(plaid_item_id="x", plaid_access_token_enc="y")
    )
    assert len(data.plaid_items) == 1