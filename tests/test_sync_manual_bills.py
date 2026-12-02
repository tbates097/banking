from unittest.mock import MagicMock

from app.bill_schedule import refresh_bill_days_from_transactions
from app.models import AppData, ManualBill, PlaidItemRecord, TransactionSnapshot
from app.plaid_sync import sync_from_plaid
from app.store import normalize_app_data


def test_normalize_app_data_locks_nonempty_manual_bills():
    data = AppData(
        manual_bills=[ManualBill(id="1", desc="Utilities", amt=80, day=12)]
    )
    out = normalize_app_data(data)
    assert out.manual_bills[0].day_locked is True


def test_refresh_never_mutates_manual_bills_even_when_unlocked():
    months = [__import__("datetime").date(2025, m, 1) for m in (8, 9, 10, 11)]
    txs = [
        TransactionSnapshot(
            transaction_id=f"t{i}",
            date=dt.isoformat(),
            amount=860.0,
            merchant_name="PENNYMAC",
            name="PENNYMAC",
            account_id="chk",
        )
        for i, dt in enumerate(months)
    ]
    data = AppData(
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
        manual_bills=[
            ManualBill(id="m1", desc="Pennymac", amt=859.7, day=6, day_locked=False),
        ],
    )
    data.transaction_cache = txs
    before = data.manual_bills[0].model_copy(deep=True)
    data, _ = refresh_bill_days_from_transactions(data)
    after = data.manual_bills[0]
    assert after.day == before.day
    assert after.amt == before.amt
    assert after.desc == before.desc


def test_sync_from_plaid_restores_manual_bill_snapshot(monkeypatch):
    bills = [ManualBill(id="m", desc="User bill", amt=77, day=19, day_locked=True)]
    data = AppData(
        manual_bills=[b.model_copy(deep=True) for b in bills],
        plaid_items=[PlaidItemRecord(item_id="i", access_token_enc="t")],
    )

    def corrupt_manual(d: AppData) -> tuple[AppData, list[str]]:
        if d.manual_bills:
            d.manual_bills[0].day = 1
            d.manual_bills[0].amt = 0.0
        return d, ["mutated"]

    monkeypatch.setattr("app.plaid_items.bank_linked", lambda _: True)
    monkeypatch.setattr("app.plaid_sync.decrypt_token", lambda _: "tok")
    client = MagicMock()
    client.transactions_recurring_get.return_value = {
        "inflow_streams": [],
        "outflow_streams": [],
    }
    monkeypatch.setattr("app.plaid_sync.plaid_client", lambda: client)
    monkeypatch.setattr("app.plaid_sync._request_transactions_refresh", lambda *a: None)
    monkeypatch.setattr("app.plaid_sync._fetch_balance_accounts", lambda *a: [])
    monkeypatch.setattr(
        "app.plaid_sync.sync_transactions", lambda _c, _a, d, _i: (d, [])
    )
    monkeypatch.setattr(
        "app.bill_schedule.refresh_bill_days_from_transactions", corrupt_manual
    )

    result = sync_from_plaid(data)
    restored = result.data.manual_bills[0]
    assert restored.day == 19
    assert restored.amt == 77
    assert restored.desc == "User bill"