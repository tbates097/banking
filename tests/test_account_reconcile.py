from app.account_reconcile import reconcile_accounts_from_transactions
from app.models import AppData, CreditCardAccount, TransactionSnapshot


def test_reconcile_checking_to_account_with_transactions():
    chk_in_cache = "YgkbPprJ04IP9p7161JdH5mpx1ObZvSqPRRkq"
    wrong_id = "other-checking-id"
    data = AppData(
        checking_account_id=wrong_id,
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="1",
                date="2025-10-01",
                amount=50,
                name="Utility",
                account_id=chk_in_cache,
            ),
        ],
    )
    accounts = [
        {
            "account_id": chk_in_cache,
            "type": "depository",
            "subtype": "checking",
            "name": "Everyday Checking",
            "mask": "1234",
        },
        {
            "account_id": wrong_id,
            "type": "depository",
            "subtype": "checking",
            "name": "Unused",
        },
    ]
    data, _ = reconcile_accounts_from_transactions(data, accounts)
    assert data.checking_account_id == chk_in_cache
    assert chk_in_cache in data.transaction_import_account_ids


def test_bill_review_excludes_credit_card_cache_only():
    from app.transaction_discovery import bill_review_transactions

    cc = "zP3Z9LoxJyI7OPENmN4kfwBA78gekEfnyVV0d"
    data = AppData(
        bill_setup_complete=False,
        checking_account_id="wrong",
        credit_cards=[
            CreditCardAccount(account_id=cc, name="Visa", source="plaid"),
        ],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="1",
                date="2025-10-01",
                amount=10,
                name="Store",
                account_id=cc,
            ),
            TransactionSnapshot(
                transaction_id="2",
                date="2025-10-02",
                amount=20,
                name="Paycheck",
                account_id="chk1",
            ),
        ],
    )
    rows = bill_review_transactions(data)
    assert len(rows) == 1
    assert rows[0].account_id == "chk1"


def test_bill_review_fallback_all_cache_during_setup():
    from app.transaction_discovery import bill_review_transactions

    cc = "zP3Z9LoxJyI7OPENmN4kfwBA78gekEfnyVV0d"
    data = AppData(
        bill_setup_complete=False,
        checking_account_id="wrong",
        credit_cards=[
            CreditCardAccount(account_id=cc, name="Visa", source="plaid"),
        ],
        transaction_import_account_ids=["wrong"],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="1",
                date="2025-10-01",
                amount=10,
                name="Store",
                account_id=cc,
            ),
        ],
    )
    rows = bill_review_transactions(data)
    assert len(rows) == 0


def test_reconcile_never_picks_credit_card():
    cc = "card-id"
    chk = "checking-id"
    data = AppData(
        checking_account_id=cc,
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="1",
                date="2025-10-01",
                amount=10,
                name="Store",
                account_id=cc,
            ),
            TransactionSnapshot(
                transaction_id="2",
                date="2025-10-02",
                amount=20,
                name="Pay",
                account_id=chk,
            ),
        ],
        credit_cards=[CreditCardAccount(account_id=cc, name="Visa", source="plaid")],
    )
    accounts = [
        {"account_id": cc, "type": "credit", "subtype": "credit card", "name": "Visa"},
        {
            "account_id": chk,
            "type": "depository",
            "subtype": "checking",
            "name": "Everyday Checking",
            "mask": "9999",
        },
    ]
    data, warnings = reconcile_accounts_from_transactions(data, accounts)
    assert data.checking_account_id == chk
    assert data.checking_account_name == "Everyday Checking"
    assert cc not in data.transaction_import_account_ids