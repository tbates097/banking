"""Regression scenarios from bill-setup review: large cache, 0 reviewable UI."""

from datetime import date, timedelta

from app.account_reconcile import (
    heal_plaid_account_types,
    is_linked_credit_card,
    reconcile_accounts_from_transactions,
)
from app.models import AppData, CreditCardAccount, TransactionSnapshot
from app.transaction_discovery import (
    bill_review_transactions,
    review_diagnostics,
    transaction_review_items,
)

# Real Plaid account ids from production logs (2026-11-29).
CHK = "YgkbPprJ04IP9p7161JdH5mpx1ObZvSqPRRkq"
CC = "zP3Z9LoxJyI7OPENmN4kfwBA78gekEfnyVV0d"


def _txn(i: int, account_id: str, *, inflow: bool = False) -> TransactionSnapshot:
    day = date.today() - timedelta(days=i % 300)
    return TransactionSnapshot(
        transaction_id=f"t{i}",
        date=day.isoformat(),
        amount=-1894.14 if inflow else 42.0,
        merchant_name="AEROTECH INC" if inflow else "Merchant",
        name="Paycheck" if inflow else "Purchase",
        account_id=account_id,
    )


def _large_cache(
    checking_count: int = 150, card_count: int = 34
) -> list[TransactionSnapshot]:
    out: list[TransactionSnapshot] = []
    n = 0
    for i in range(checking_count):
        out.append(_txn(n, CHK, inflow=(i % 14 == 0)))
        n += 1
    for i in range(card_count):
        out.append(_txn(n, CC))
        n += 1
    return out


def _apply_load_normalization(data: AppData) -> AppData:
    """Same rules as app.store.normalize_app_data (without DB/crypto imports)."""
    data = data.model_copy(deep=True)
    if data.transactions_lookback_days < 365:
        data.transactions_lookback_days = 365
    heal_plaid_account_types(data)
    if data.transaction_import_account_ids:
        data.transaction_import_account_ids = [
            i
            for i in data.transaction_import_account_ids
            if i and not is_linked_credit_card(data, i)
        ]
    if data.transaction_cache:
        needs = False
        if data.checking_account_id and is_linked_credit_card(
            data, data.checking_account_id
        ):
            needs = True
        ids = set(data.transaction_import_account_ids or [])
        if data.checking_account_id:
            ids.add(data.checking_account_id)
        cached = {t.account_id for t in data.transaction_cache if t.account_id}
        if ids and cached and not cached.intersection(ids):
            needs = True
        if needs:
            data, _ = reconcile_accounts_from_transactions(data, [])
    return data


def _assert_setup_shows_review(
    data: AppData, *, min_reviewable: int, min_ui_rows: int | None = None
) -> None:
    min_ui_rows = min_ui_rows if min_ui_rows is not None else min_reviewable
    diag = review_diagnostics(data)
    reviewable = bill_review_transactions(data)
    ui_rows = transaction_review_items(data)
    assert diag["raw_cache_size"] == len(data.transaction_cache)
    assert diag["checking_transactions_cached"] >= min_reviewable, diag
    assert len(reviewable) >= min_reviewable, (
        f"bill_review_transactions={len(reviewable)} "
        f"depository_review={diag.get('depository_review_account_ids')}"
    )
    assert len(ui_rows) >= min_ui_rows, (
        f"transaction_review_items={len(ui_rows)} window "
        f"{diag['window_start']}–{diag['window_end']}"
    )
    assert diag["transactions_in_review_window"] >= min_ui_rows


def test_production_cache_stale_credit_type_on_checking_not_linked_card():
    """Checking txs were hidden when plaid_account_types[CHK]='credit' but CHK not in credit_cards."""
    data = AppData(
        bill_setup_complete=False,
        checking_account_id=CC,
        transaction_import_account_ids=[CC],
        plaid_account_types={CHK: "credit", CC: "credit"},
        credit_cards=[CreditCardAccount(account_id=CC, name="Visa", source="plaid")],
        transaction_cache=_large_cache(),
        last_transactions_sync_status="HISTORICAL_UPDATE_COMPLETE",
    )
    _assert_setup_shows_review(data, min_reviewable=150, min_ui_rows=50)


def test_production_cache_wrong_import_ids_still_reviewable_in_setup():
    data = AppData(
        bill_setup_complete=False,
        checking_account_id="stale-never-in-cache",
        transaction_import_account_ids=["stale-never-in-cache", CC],
        credit_cards=[CreditCardAccount(account_id=CC, name="Visa", source="plaid")],
        plaid_account_types={CHK: "depository", CC: "credit"},
        transaction_cache=_large_cache(),
    )
    _assert_setup_shows_review(data, min_reviewable=150, min_ui_rows=50)


def test_normalize_heals_stale_types_on_load():
    data = AppData(
        bill_setup_complete=False,
        plaid_account_types={CHK: "credit", CC: "credit"},
        credit_cards=[CreditCardAccount(account_id=CC, name="Visa", source="plaid")],
        transaction_cache=_large_cache()[:20],
    )
    healed = _apply_load_normalization(data)
    assert healed.plaid_account_types[CHK] == "depository"
    assert healed.plaid_account_types[CC] == "credit"
    assert len(bill_review_transactions(healed)) >= 15


def test_sync_reconcile_then_setup_review():
    data = AppData(
        bill_setup_complete=False,
        checking_account_id=CC,
        credit_cards=[CreditCardAccount(account_id=CC, name="Visa", source="plaid")],
        transaction_cache=_large_cache(),
    )
    accounts = [
        {
            "account_id": CHK,
            "type": "depository",
            "subtype": "checking",
            "name": "Premier Checking",
            "mask": "4321",
        },
        {
            "account_id": CC,
            "type": "credit",
            "subtype": "credit card",
            "name": "Rewards Visa",
        },
    ]
    data, _ = reconcile_accounts_from_transactions(data, accounts)
    assert data.checking_account_id == CHK
    assert CHK in data.transaction_import_account_ids
    assert CC not in data.transaction_import_account_ids
    _assert_setup_shows_review(data, min_reviewable=150, min_ui_rows=50)


def test_misclassified_checking_in_credit_cards_list_uses_payroll_inference():
    """If checking was incorrectly merged into credit_cards, paycheck inflows still surface it."""
    data = AppData(
        bill_setup_complete=False,
        credit_cards=[
            CreditCardAccount(account_id=CC, name="Visa", source="plaid"),
            CreditCardAccount(account_id=CHK, name="Wrong", source="plaid"),
        ],
        transaction_cache=_large_cache(),
    )
    dep = {aid for aid in review_diagnostics(data)["depository_review_account_ids"]}
    assert CHK in dep
    _assert_setup_shows_review(data, min_reviewable=150, min_ui_rows=50)


def test_cc_payment_credits_do_not_become_bill_setup_account():
    """Card payments (negative on credit) must not beat a depository account for review."""
    from app.account_reconcile import depository_review_account_ids

    cache = [
        TransactionSnapshot(
            transaction_id=f"cc-pay-{i}",
            date=(date.today() - timedelta(days=i % 60)).isoformat(),
            amount=-25.0,
            name="Payment",
            account_id=CC,
        )
        for i in range(40)
    ]
    cache += [_txn(i, CHK) for i in range(30)]
    data = AppData(
        bill_setup_complete=False,
        credit_cards=[
            CreditCardAccount(account_id=CC, name="Venture", mask="7567", source="plaid"),
        ],
        plaid_account_types={CHK: "depository", CC: "credit"},
        transaction_cache=cache,
    )
    dep = depository_review_account_ids(data)
    assert CC not in dep
    assert CHK in dep
    rows = bill_review_transactions(data)
    assert all(t.account_id != CC for t in rows)


def test_user_bill_label_accounts_override_inference():
    data = AppData(
        bill_setup_complete=False,
        bill_label_account_ids=[CHK],
        credit_cards=[CreditCardAccount(account_id=CC, name="Venture", source="plaid")],
        transaction_cache=_large_cache(),
    )
    rows = bill_review_transactions(data)
    assert len(rows) >= 140
    assert all(t.account_id == CHK for t in rows if t.account_id)


def test_heal_plaid_account_types_does_not_unhide_real_credit_card():
    data = AppData(
        credit_cards=[CreditCardAccount(account_id=CC, name="Visa", source="plaid")],
        plaid_account_types={CC: "credit"},
        transaction_cache=[_txn(0, CC)],
    )
    heal_plaid_account_types(data)
    assert data.plaid_account_types[CC] == "credit"
    assert len(bill_review_transactions(AppData(
        bill_setup_complete=False,
        credit_cards=data.credit_cards,
        plaid_account_types=data.plaid_account_types,
        transaction_cache=data.transaction_cache,
    ))) == 0