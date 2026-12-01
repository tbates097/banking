from datetime import date, timedelta

from app.card_metrics_archive import merge_card_metrics_archive, metrics_transaction_feed
from app.models import AppData, CreditCardAccount, TransactionSnapshot
from app.spending_metrics import spending_metrics_payload


def _tx(tid: str, d: date, amt: float, aid: str) -> TransactionSnapshot:
    return TransactionSnapshot(
        transaction_id=tid,
        date=d.isoformat(),
        amount=amt,
        name="Shop",
        account_id=aid,
    )


def test_archive_retains_older_card_txs_after_simulated_sync():
    today = date.today()
    old = today - timedelta(days=120)
    recent = today.replace(day=5)
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="cc1", name="Venture", mask="7567", pay_priority=0),
        ],
        card_metrics_archive=[_tx("old1", old, 50, "cc1")],
        transaction_cache=[_tx("new1", recent, 25, "cc1")],
    )
    data = merge_card_metrics_archive(data)
    assert len(data.card_metrics_archive) == 2
    feed = metrics_transaction_feed(data)
    assert len(feed) == 2


def test_spend_series_omits_zero_months_for_card_filter():
    today = date.today()
    cur = today.replace(day=10)
    prev = (cur.replace(day=1) - timedelta(days=1)).replace(day=15)
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="cc1", name="Venture", pay_priority=0),
        ],
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
        card_metrics_archive=[_tx("c1", cur, 40, "cc1")],
        transaction_cache=[
            _tx("c1", cur, 40, "cc1"),
            _tx("h1", prev, 30, "chk"),
        ],
    )
    payload = spending_metrics_payload(data, table_account_id="cc1", include_transactions=False)
    assert all(p["amount"] > 0 for p in payload["spend_series"])
    assert len(payload["spend_series"]) == 1