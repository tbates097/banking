from app.models import AppData, CreditCardAccount, PlaidLinkedAccount, TransactionSnapshot
from app.onboarding import reset_bill_setup
from app.plaid_accounts import validate_bill_account_alignment

CHK = "checking-id"
CC = "card-id"


def test_validate_clears_mismatched_checking_with_warning():
    data = AppData(
        checking_account_id=CHK,
        checking_account_name="Old",
        transaction_import_account_ids=[CHK],
        plaid_linked_accounts=[
            PlaidLinkedAccount(
                account_id=CC,
                name="Venture",
                type="credit",
                txs_cached=100,
            ),
            PlaidLinkedAccount(
                account_id=CHK,
                name="Checking",
                type="depository",
                txs_cached=0,
            ),
        ],
        credit_cards=[CreditCardAccount(account_id=CC, name="Venture", source="plaid")],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="1",
                date="2025-10-01",
                amount=10,
                name="Store",
                account_id=CC,
            ),
        ],
        bill_label_account_ids=[],
    )
    warns = validate_bill_account_alignment(data)
    assert any("different account" in w.lower() for w in warns)
    assert data.checking_account_id is None


def test_bill_review_empty_when_link_is_credit_cards_only():
    from app.transaction_discovery import bill_review_transactions

    data = AppData(
        bill_setup_complete=False,
        plaid_linked_accounts=[
            PlaidLinkedAccount(
                account_id=CC, name="Venture", type="credit", txs_cached=175
            ),
        ],
        credit_cards=[CreditCardAccount(account_id=CC, name="Venture", source="plaid")],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="1",
                date="2025-10-01",
                amount=10,
                name="Store",
                account_id=CC,
            ),
        ],
    )
    assert bill_review_transactions(data) == []


def test_reset_clears_bill_label_accounts():
    data = AppData(
        bill_setup_complete=True,
        bill_label_account_ids=[CHK],
        merchant_roles={"x": "bill"},
    )
    reset_bill_setup(data)
    assert data.bill_label_account_ids == []
    assert data.bill_setup_complete is False