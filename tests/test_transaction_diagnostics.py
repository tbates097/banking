from datetime import date, timedelta

from app.models import AppData, CreditCardAccount, TransactionSnapshot
from app.transaction_diagnostics import (
    planner_card_depth,
    sync_depth_summary_line,
    transaction_depth_diagnostics,
)


def _tx(tid: str, d: date, amt: float, aid: str) -> TransactionSnapshot:
    return TransactionSnapshot(
        transaction_id=tid,
        date=d.isoformat(),
        amount=amt,
        name="Shop",
        account_id=aid,
    )


def test_planner_card_depth_aggregates_legacy_ids():
    today = date.today()
    old = (today.replace(day=1) - timedelta(days=200)).replace(day=1)
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="new", name="Savor", mask="6698", pay_priority=0),
        ],
        plaid_account_masks={"old": "6698", "new": "6698"},
        plaid_account_types={"old": "credit", "new": "credit"},
    )
    data.transaction_cache = [
        _tx(f"o{i}", old, 10, "old") for i in range(50)
    ] + [_tx(f"n{i}", today.replace(day=5), 5, "new") for i in range(5)]
    rows = planner_card_depth(data)
    assert len(rows) == 1
    assert rows[0]["txn_count_total"] == 55
    assert rows[0]["txn_count_on_current_id"] == 5
    assert rows[0]["span_days"] > 60


def test_transaction_depth_includes_funnel():
    data = AppData(
        credit_cards=[CreditCardAccount(account_id="c1", name="Card", pay_priority=0)],
    )
    data.transaction_cache = [_tx("1", date.today(), 20, "c1")]
    payload = transaction_depth_diagnostics(data)
    assert payload["metrics_funnel"]["metrics_credit_card_rows"] >= 1
    assert "planner_card_depth" in payload


def test_sync_depth_summary_mentions_cards():
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="new", name="Savor", mask="6698", pay_priority=0),
        ],
        plaid_account_masks={"new": "6698"},
        last_sync_transaction_stats={"added": 100, "pages": 3},
        last_transactions_sync_status="HISTORICAL_UPDATE_COMPLETE",
    )
    data.transaction_cache = [_tx("1", date.today(), 12, "new")]
    line = sync_depth_summary_line(data)
    assert "Savor" in line
    assert "6698" in line