from app.plaid_sync import _pick_checking_account


def test_pick_checking_prefers_checking_subtype():
    accounts = [
        {"account_id": "sav", "type": "depository", "subtype": "savings"},
        {"account_id": "chk", "type": "depository", "subtype": "checking", "name": "Checking"},
    ]
    checking, ids = _pick_checking_account(accounts)
    assert checking["account_id"] == "chk"
    assert "chk" in ids
    assert "sav" not in ids


def test_transaction_allowed_by_import_set():
    from app.models import AppData
    from app.transaction_discovery import _transaction_allowed

    data = AppData(
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
    )
    assert _transaction_allowed(data, "chk")
    assert not _transaction_allowed(data, "cc1")