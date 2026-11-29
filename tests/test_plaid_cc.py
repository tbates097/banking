from app.credit_cards import (
    account_to_card,
    allocate_card_suggestions,
    is_credit_account,
    merge_credit_cards_from_plaid,
)
from app.models import AppData, CreditCardAccount


def test_is_credit_account():
    assert is_credit_account({"type": "credit", "subtype": "credit card"})
    assert not is_credit_account({"type": "depository", "subtype": "checking"})


def test_merge_preserves_manual_when_no_plaid_cards():
    data = AppData(
        credit_cards=[
            CreditCardAccount(
                account_id="manual-1",
                name="Cap One",
                balance=500,
                source="manual",
            )
        ]
    )
    count, warnings = merge_credit_cards_from_plaid(
        data, [{"type": "depository", "subtype": "checking", "account_id": "c1"}]
    )
    assert count == 0
    assert len(data.credit_cards) == 1
    assert data.credit_cards[0].source == "manual"
    assert warnings


def test_merge_demotes_disconnected_plaid_cards_to_manual():
    data = AppData(
        credit_cards=[
            CreditCardAccount(
                account_id="old-cc",
                name="Venture",
                balance=800,
                source="plaid",
            )
        ]
    )
    count, warnings = merge_credit_cards_from_plaid(
        data, [{"type": "depository", "subtype": "checking", "account_id": "c1"}]
    )
    assert count == 0
    assert len(data.credit_cards) == 1
    assert data.credit_cards[0].source == "manual"
    assert data.credit_cards[0].name == "Venture"
    assert warnings


def test_merge_updates_plaid_cards():
    data = AppData()
    accts = [
        {
            "account_id": "cc1",
            "type": "credit",
            "subtype": "credit card",
            "name": "Visa",
            "mask": "1234",
            "balances": {"current": 1200.5},
        }
    ]
    count, _ = merge_credit_cards_from_plaid(data, accts)
    assert count == 1
    assert data.credit_cards[0].balance == 1200.5
    assert data.credit_cards[0].source == "plaid"


def test_allocate_by_priority():
    cards = [
        CreditCardAccount(
            account_id="a", name="A", balance=800, pay_priority=0, source="manual"
        ),
        CreditCardAccount(
            account_id="b", name="B", balance=400, pay_priority=1, source="manual"
        ),
    ]
    out = allocate_card_suggestions(500, cards)
    assert len(out) == 1
    assert out[0]["suggested_amount"] == 500
    out2 = allocate_card_suggestions(900, cards)
    assert len(out2) == 2
    assert sum(x["suggested_amount"] for x in out2) == 900


def test_account_to_card_abs_balance():
    card = account_to_card(
        {
            "account_id": "x",
            "name": "Card",
            "balances": {"current": -300},
        }
    )
    assert card.balance == 300.0