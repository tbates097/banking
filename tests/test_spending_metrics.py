from datetime import date, timedelta

from app.models import AppData, CreditCardAccount, PlaidLinkedAccount, TransactionSnapshot
from app.account_reconcile import credit_card_account_aliases, heal_plaid_account_types
from app.spending_metrics import (
    apply_spending_merchant_patch,
    enriched_spending_rows,
    spending_metrics_payload,
    spending_table_items,
    suggest_spending_category,
)
from app.stream_review import normalize_merchant


def _tx(
    tid: str,
    d: date,
    amt: float,
    account_id: str,
    merchant: str = "Shop",
    pfc_primary: str | None = None,
    pfc_detailed: str | None = None,
) -> TransactionSnapshot:
    return TransactionSnapshot(
        transaction_id=tid,
        date=d.isoformat(),
        amount=amt,
        merchant_name=merchant,
        name=merchant,
        account_id=account_id,
        pfc_primary=pfc_primary,
        pfc_detailed=pfc_detailed,
    )


def test_pfc_mapping_food():
    tx = _tx("a", date(2025, 6, 1), 12, "cc1", pfc_primary="FOOD_AND_DRINK")
    cat_id, label = suggest_spending_category(tx)
    assert cat_id == "food_and_drink"
    assert "Food" in label


def test_monthly_rollup_two_cards():
    today = date.today()
    cur_month = today.replace(day=5)
    prev_month = (cur_month.replace(day=1) - timedelta(days=1)).replace(day=2)
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="cc1", name="Card A", pay_priority=0),
            CreditCardAccount(account_id="cc2", name="Card B", pay_priority=1),
        ],
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
    )
    data.transaction_cache = [
        _tx("1", cur_month, 50, "cc1"),
        _tx("2", cur_month.replace(day=10), 30, "cc2"),
        _tx("3", prev_month, 20, "cc1"),
    ]
    payload = spending_metrics_payload(data)
    mk = cur_month.strftime("%Y-%m")
    row = next(m for m in payload["months"] if m["month"] == mk)
    assert row["by_card"]["cc1"] == 50
    assert row["by_card"]["cc2"] == 30
    assert row["aggregate"] == 80


def test_checking_excludes_bills_and_cc_payments():
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="cc1", name="Venture", mask="1234", pay_priority=0),
        ],
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
        merchant_roles={"electric co": "bill"},
    )
    d = date.today().replace(day=3)
    data.transaction_cache = [
        _tx("b1", d, 80, "chk", "Electric Co"),
        _tx("p1", d.replace(day=4), 200, "chk", "CAPITAL ONE PAYMENT", pfc_primary="LOAN_PAYMENTS"),
        _tx("d1", d.replace(day=5), 25, "chk", "Corner Cafe", pfc_primary="FOOD_AND_DRINK"),
    ]
    rows = enriched_spending_rows(data)
    amounts = [r["amount"] for r in rows if r["source"] == "checking"]
    assert amounts == [25]


def test_merchant_category_override():
    data = AppData(
        credit_cards=[CreditCardAccount(account_id="cc1", name="Card", pay_priority=0)],
    )
    norm = normalize_merchant("Star Mart")
    data = apply_spending_merchant_patch(data, norm, "groceries")
    data.transaction_cache = [
        _tx("x", date.today().replace(day=7), 40, "cc1", "Star Mart", pfc_primary="GENERAL_MERCHANDISE"),
    ]
    rows = enriched_spending_rows(data)
    assert len(rows) == 1
    assert rows[0]["category_id"] == "groceries"
    assert rows[0]["needs_category_review"] is False


def test_payload_lookback_and_table_month_filter():
    today = date.today()
    d = today.replace(day=8)
    data = AppData(
        credit_cards=[CreditCardAccount(account_id="cc1", name="Card", pay_priority=0)],
        transactions_lookback_days=730,
    )
    data.transaction_cache = [
        _tx("a", d, 10, "cc1", "A"),
        _tx("b", (d.replace(day=1) - timedelta(days=40)), 20, "cc1", "B"),
    ]
    mk = d.strftime("%Y-%m")
    payload = spending_metrics_payload(data, table_month=mk)
    assert payload["lookback_days"] == 730
    assert payload["earliest_month"] is not None
    assert all(t["month"] == mk for t in payload["transactions"])
    assert len(spending_table_items(data, month=mk)) == 1


def test_category_patch_updates_month_rollup():
    today = date.today().replace(day=10)
    data = AppData(
        credit_cards=[CreditCardAccount(account_id="cc1", name="Card", pay_priority=0)],
    )
    data.transaction_cache = [
        _tx("1", today, 50, "cc1", "Cafe X", pfc_primary="GENERAL_MERCHANDISE"),
    ]
    norm = normalize_merchant("Cafe X")
    data = apply_spending_merchant_patch(data, norm, "food_and_drink")
    payload = spending_metrics_payload(data, include_transactions=False)
    mk = today.strftime("%Y-%m")
    row = next(m for m in payload["months"] if m["month"] == mk)
    food = next(c for c in row["by_category"] if c["category_id"] == "food_and_drink")
    assert food["amount"] == 50


def test_models_default_lookback_730():
    assert AppData().transactions_lookback_days == 730


def test_metrics_includes_legacy_plaid_credit_account_ids():
    today = date.today()
    old = (today.replace(day=1) - timedelta(days=120)).replace(day=5)
    recent = today.replace(day=8)
    data = AppData(
        credit_cards=[
            CreditCardAccount(
                account_id="cc_new",
                name="Venture",
                mask="7567",
                pay_priority=0,
                source="plaid",
            ),
        ],
        plaid_account_types={"cc_old": "credit", "cc_new": "credit"},
        plaid_linked_accounts=[
            PlaidLinkedAccount(
                account_id="cc_old",
                name="Venture",
                mask="7567",
                type="credit",
                txs_cached=80,
            ),
            PlaidLinkedAccount(
                account_id="cc_new",
                name="Venture",
                mask="7567",
                type="credit",
                txs_cached=12,
            ),
        ],
        transactions_lookback_days=730,
    )
    data.transaction_cache = [
        _tx("old", old, 200, "cc_old", "Store"),
        _tx("new", recent, 50, "cc_new", "Store"),
    ]
    aliases = credit_card_account_aliases(data)
    assert aliases["cc_old"] == "cc_new"
    heal_plaid_account_types(data)
    assert data.plaid_account_types["cc_old"] == "credit"
    payload = spending_metrics_payload(data, include_transactions=False)
    mk_old = old.strftime("%Y-%m")
    mk_new = recent.strftime("%Y-%m")
    by = {m["month"]: m for m in payload["months"]}
    assert by[mk_old]["by_card"]["cc_new"] == 200
    assert by[mk_new]["by_card"]["cc_new"] == 50


def test_metrics_maps_orphan_credit_by_mask_registry_and_negative_amounts():
    today = date.today()
    old = (today.replace(day=1) - timedelta(days=200)).replace(day=3)
    data = AppData(
        credit_cards=[
            CreditCardAccount(
                account_id="cc_new",
                name="Savor",
                mask="6698",
                pay_priority=0,
                source="plaid",
            ),
        ],
        plaid_account_masks={"cc_old": "6698", "cc_new": "6698"},
        plaid_account_types={"cc_old": "credit", "cc_new": "credit"},
        transactions_lookback_days=730,
    )
    data.transaction_cache = [
        _tx("1", old, -45.5, "cc_old", "Walmart"),
        _tx("2", today.replace(day=9), 12, "cc_new", "Cafe"),
    ]
    payload = spending_metrics_payload(data, include_transactions=False)
    mk_old = old.strftime("%Y-%m")
    by = {m["month"]: m for m in payload["months"]}
    assert by[mk_old]["by_card"]["cc_new"] == 45.5