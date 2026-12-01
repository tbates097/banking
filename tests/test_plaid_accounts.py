from app.models import AppData, CreditCardAccount, PlaidLinkedAccount, TransactionSnapshot
from app.onboarding import reset_bill_setup
from app.plaid_accounts import linked_accounts_payload, validate_bill_account_alignment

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


def test_linked_accounts_aggregates_credit_tx_counts_by_card():
    savor_new = "savor-new"
    savor_old = "savor-old"
    data = AppData(
        credit_cards=[
            CreditCardAccount(
                account_id=savor_new, name="Savor", mask="6698", pay_priority=0
            ),
        ],
        plaid_account_masks={savor_old: "6698", savor_new: "6698"},
        plaid_account_types={savor_old: "credit", savor_new: "credit"},
        plaid_linked_accounts=[
            PlaidLinkedAccount(
                account_id=savor_new,
                name="Savor",
                mask="6698",
                type="credit",
                txs_cached=9,
            ),
            PlaidLinkedAccount(
                account_id=savor_old,
                name="Savor",
                mask="6698",
                type="credit",
                txs_cached=171,
            ),
        ],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id=f"o{i}",
                date="2025-06-01",
                amount=10.0,
                name="Shop",
                account_id=savor_old,
            )
            for i in range(171)
        ]
        + [
            TransactionSnapshot(
                transaction_id=f"n{i}",
                date="2026-11-01",
                amount=5.0,
                name="Cafe",
                account_id=savor_new,
            )
            for i in range(9)
        ],
    )
    payload = linked_accounts_payload(data)
    savor_rows = [a for a in payload["accounts"] if "Savor" in (a["name"] or "")]
    assert len(savor_rows) == 1
    assert savor_rows[0]["txs_cached"] == 180
    assert savor_rows[0]["txs_cached_direct"] == 9


def test_reset_clears_bill_label_accounts():
    data = AppData(
        bill_setup_complete=True,
        bill_label_account_ids=[CHK],
        merchant_roles={"x": "bill"},
    )
    reset_bill_setup(data)
    assert data.bill_label_account_ids == []
    assert data.bill_setup_complete is False