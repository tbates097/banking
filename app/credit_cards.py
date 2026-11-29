from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.models import AppData, CreditCardAccount

log = logging.getLogger(__name__)

CREDIT_SUBTYPES = frozenset(
    {"credit card", "paypal", "charge card", "credit", "overdraft"}
)


def is_credit_account(acct: dict[str, Any]) -> bool:
    if (acct.get("type") or "").lower() == "credit":
        return True
    subtype = (acct.get("subtype") or "").lower()
    return subtype in CREDIT_SUBTYPES


def balance_owed(balances: dict[str, Any] | None) -> float:
    if not balances:
        return 0.0
    cur = balances.get("current")
    if cur is None:
        cur = balances.get("available")
    if cur is None:
        return 0.0
    return abs(float(cur))


def account_to_card(acct: dict[str, Any]) -> CreditCardAccount:
    balances = acct.get("balances") or {}
    name = acct.get("official_name") or acct.get("name") or "Credit card"
    limit = balances.get("limit")
    return CreditCardAccount(
        account_id=acct["account_id"],
        name=name,
        mask=acct.get("mask"),
        balance=balance_owed(balances),
        limit=float(limit) if limit is not None else None,
        source="plaid",
        last_synced=datetime.now(timezone.utc).isoformat(),
    )


def merge_credit_cards_from_plaid(
    data: AppData, accounts: list[dict[str, Any]]
) -> tuple[int, list[str]]:
    warnings: list[str] = []
    plaid_new: list[CreditCardAccount] = []
    for acct in accounts:
        if not is_credit_account(acct):
            continue
        plaid_new.append(account_to_card(acct))

    if not plaid_new:
        warnings.append(
            "No credit card accounts from bank — add cards manually below."
        )

    manual = [c for c in data.credit_cards if c.source == "manual"]
    by_id = {c.account_id: c for c in data.credit_cards if c.source == "plaid"}
    new_ids = {c.account_id for c in plaid_new}
    demoted: list[CreditCardAccount] = []
    for card in data.credit_cards:
        if card.source == "plaid" and card.account_id not in new_ids:
            retained = card.model_copy(deep=True)
            retained.source = "manual"
            demoted.append(retained)
            warnings.append(
                f"Card {card.name} is no longer on the active bank link — kept "
                "as a manual card (balances won't auto-sync until re-linked)."
            )
    merged_plaid: list[CreditCardAccount] = []
    for card in plaid_new:
        prev = by_id.get(card.account_id)
        if prev:
            card.pay_priority = prev.pay_priority
        merged_plaid.append(card)

    merged_plaid.sort(key=lambda c: c.pay_priority)
    seen = {c.account_id for c in manual}
    for c in demoted:
        if c.account_id not in seen:
            manual.append(c)
            seen.add(c.account_id)
    data.credit_cards = manual + merged_plaid
    return len(merged_plaid), warnings


def allocate_card_suggestions(
    discretionary: float, cards: list[CreditCardAccount]
) -> list[dict[str, Any]]:
    if discretionary <= 0 or not cards:
        return []
    ordered = sorted(cards, key=lambda c: (c.pay_priority, -c.balance))
    remaining = discretionary
    out: list[dict[str, Any]] = []
    for card in ordered:
        if remaining <= 0 or card.balance <= 0:
            suggested = 0.0
        else:
            suggested = min(remaining, card.balance)
            remaining -= suggested
        if suggested > 0:
            out.append(
                {
                    "account_id": card.account_id,
                    "name": card.name,
                    "mask": card.mask,
                    "balance": round(card.balance, 2),
                    "suggested_amount": round(suggested, 2),
                    "source": card.source,
                }
            )
    return out