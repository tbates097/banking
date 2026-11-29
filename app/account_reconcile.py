from __future__ import annotations

from collections import Counter
from typing import Any

from app.credit_cards import is_credit_account
from app.models import AppData


def _credit_card_account_ids(data: AppData) -> set[str]:
    return {c.account_id for c in data.credit_cards if c.account_id}


def is_account_credit(data: AppData, account_id: str | None) -> bool:
    if not account_id:
        return False
    if account_id in _credit_card_account_ids(data):
        return True
    return data.plaid_account_types.get(account_id) == "credit"


def is_account_depository(
    data: AppData, account_id: str, by_id: dict[str, dict[str, Any]]
) -> bool:
    if is_account_credit(data, account_id):
        return False
    acct = by_id.get(account_id)
    if acct:
        return (acct.get("type") or "").lower() == "depository"
    return data.plaid_account_types.get(account_id) == "depository"


def refresh_plaid_account_types(data: AppData, accounts: list[dict[str, Any]]) -> None:
    for acct in accounts:
        aid = acct.get("account_id")
        if not aid:
            continue
        if is_credit_account(acct):
            data.plaid_account_types[aid] = "credit"
        elif (acct.get("type") or "").lower() == "depository":
            data.plaid_account_types[aid] = "depository"


def _pick_depository_checking_id(
    data: AppData,
    by_id: dict[str, dict[str, Any]],
    counts: Counter[str],
) -> str | None:
    depository = [
        a
        for a in by_id.values()
        if (a.get("type") or "").lower() == "depository"
    ]
    if not depository:
        for aid, cnt in counts.most_common():
            if is_account_depository(data, aid, by_id) and cnt > 0:
                return aid
        return None
    for a in depository:
        if (a.get("subtype") or "").lower() == "checking":
            aid = a["account_id"]
            if counts.get(aid, 0) > 0:
                return aid
    scored = [
        (a["account_id"], counts.get(a["account_id"], 0))
        for a in depository
    ]
    scored = [x for x in scored if x[1] > 0]
    if scored:
        return max(scored, key=lambda x: x[1])[0]
    checking = next(
        (a for a in depository if (a.get("subtype") or "").lower() == "checking"),
        None,
    )
    if checking:
        return checking["account_id"]
    return depository[0]["account_id"]


def _apply_checking_meta(data: AppData, account_id: str, by_id: dict[str, Any]) -> None:
    data.checking_account_id = account_id
    acct = by_id.get(account_id) or {}
    data.checking_account_name = (
        acct.get("official_name")
        or acct.get("name")
        or data.checking_account_name
        or "Checking"
    )
    data.checking_account_mask = acct.get("mask") or data.checking_account_mask


def reconcile_accounts_from_transactions(
    data: AppData, balance_accounts: list[dict[str, Any]]
) -> tuple[AppData, list[str]]:
    """Align checking / import account ids with depository accounts that have transactions."""
    warnings: list[str] = []
    if not data.transaction_cache:
        return data, warnings

    by_id = {a["account_id"]: a for a in balance_accounts if a.get("account_id")}
    if balance_accounts:
        refresh_plaid_account_types(data, balance_accounts)

    cached_ids = {t.account_id for t in data.transaction_cache if t.account_id}
    counts = Counter(
        t.account_id
        for t in data.transaction_cache
        if t.account_id and not is_account_credit(data, t.account_id)
    )

    depository_in_cache = [
        aid
        for aid in cached_ids
        if is_account_depository(data, aid, by_id)
    ]
    if depository_in_cache:
        merged = set(data.transaction_import_account_ids or []) | set(
            depository_in_cache
        )
        data.transaction_import_account_ids = [
            i for i in merged if not is_account_credit(data, i)
        ]

    cid = data.checking_account_id
    checking_bad = (
        not cid
        or is_account_credit(data, cid)
        or cid not in cached_ids
    )
    if not checking_bad and cid:
        return data, warnings

    if not by_id and not any(
        is_account_depository(data, aid, by_id) for aid in cached_ids
    ):
        if cid and is_account_credit(data, cid):
            warnings.append(
                "Checking was linked to a credit card account — run Sync from bank "
                "to relink your checking account."
            )
            data.checking_account_id = None
        return data, warnings

    if not counts:
        return data, warnings

    best_id = _pick_depository_checking_id(data, by_id, counts)
    if not best_id or is_account_credit(data, best_id):
        warnings.append(
            "No checking/depository transactions found in cache (credit card only?)."
        )
        return data, warnings

    _apply_checking_meta(data, best_id, by_id)
    if best_id not in data.transaction_import_account_ids:
        data.transaction_import_account_ids.append(best_id)
    warnings.append(
        f"Primary account for bills set to {data.checking_account_name} "
        "(depository account with your transaction history)."
    )
    return data, warnings