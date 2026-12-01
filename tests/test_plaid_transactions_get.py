from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.models import AppData, CreditCardAccount, TransactionSnapshot
from app.plaid_transactions_get import probe_credit_card_get_vs_cache, transactions_get_for_account


def test_transactions_get_for_account_paginates():
    client = MagicMock()

    def page1(*_a, **_k):
        return SimpleNamespace(
            to_dict=lambda: {
                "total_transactions": 3,
                "transactions": [
                    {"transaction_id": "a", "date": "2025-01-01", "amount": 1},
                    {"transaction_id": "b", "date": "2025-01-02", "amount": 2},
                ],
            }
        )

    def page2(*_a, **_k):
        return SimpleNamespace(
            to_dict=lambda: {
                "total_transactions": 3,
                "transactions": [
                    {"transaction_id": "c", "date": "2025-01-03", "amount": 3},
                ],
            }
        )

    client.transactions_get.side_effect = [page1(), page2()]
    start = date(2025, 1, 1)
    end = date(2025, 1, 31)
    rows, total = transactions_get_for_account(client, "tok", "acc", start, end)
    assert total == 3
    assert len(rows) == 3
    assert client.transactions_get.call_count == 2


def test_probe_flags_when_get_beats_cache():
    client = MagicMock()
    today = date.today()

    client.transactions_get.return_value = SimpleNamespace(
        to_dict=lambda: {
            "total_transactions": 50,
            "transactions": [
                {
                    "transaction_id": f"t{i}",
                    "date": (today - timedelta(days=i)).isoformat(),
                    "amount": 5,
                }
                for i in range(50)
            ],
        }
    )
    data = AppData(
        credit_cards=[
            CreditCardAccount(account_id="cc1", name="Venture", mask="7567", pay_priority=0),
        ],
        plaid_items=[
            __import__(
                "app.models", fromlist=["PlaidItemRecord"]
            ).PlaidItemRecord(
                item_id="i1",
                access_token_enc="plain-token",
            )
        ],
        plaid_linked_accounts=[
            __import__(
                "app.models", fromlist=["PlaidLinkedAccount"]
            ).PlaidLinkedAccount(
                account_id="cc1",
                name="Venture",
                type="credit",
                plaid_item_id="i1",
            )
        ],
        transaction_cache=[
            TransactionSnapshot(
                transaction_id="local1",
                date=today.isoformat(),
                amount=10,
                name="X",
                account_id="cc1",
            )
        ],
    )
    with patch("app.plaid_transactions_get.decrypt_token", return_value="access-tok"):
        result = probe_credit_card_get_vs_cache(data, client)
    assert result["transactions_get_can_help"] is True
    assert result["cards"][0]["current_id_get_count"] == 50