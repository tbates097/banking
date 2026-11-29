from __future__ import annotations

from collections import Counter
from typing import Any

from app.models import AppData


def _credit_card_account_ids(data: AppData) -> set[str]:
    return {c.account_id for c in data.credit_cards if c.account_id}


def reconcile_accounts_from_transactions(
    data: AppData, balance_accounts: list[dict[str, Any]]
) -> tuple[AppData, list[str]]:
    """Align checking / import account ids with accounts that actually have transactions."""
    warnings: list[str] = []
    if not data.transaction_cache:
        return data, warnings

    by_id = {a["account_id"]: a for a in balance_accounts if a.get("account_id")}
    cc_ids = _credit_card_account_ids(data)
    cached_ids = {t.account_id for t in data.transaction_cache if t.account_id}

    counts = Counter(
        t.account_id
        for t in data.transaction_cache
        if t.account_id and t.account_id not in cc_ids
    )
    if not counts:
        counts = Counter(
            t.account_id for t in data.transaction_cache if t.account_id
        )

    depository_in_cache: list[str] = []
    for aid in cached_ids:
        if aid in cc_ids:
            continue
        acct = by_id.get(aid)
        if acct is None:
            depository_in_cache.append(aid)
        elif (acct.get("type") or "").lower() == "depository":
            depository_in_cache.append(aid)

    if depository_in_cache:
        merged = set(data.transaction_import_account_ids or []) | set(
            depository_in_cache
        )
        data.transaction_import_account_ids = list(merged)

    if counts and (
        not data.checking_account_id
        or data.checking_account_id not in cached_ids
    ):
        best_id = counts.most_common(1)[0][0]
        acct = by_id.get(best_id)
        data.checking_account_id = best_id
        if acct:
            data.checking_account_name = (
                acct.get("official_name") or acct.get("name") or "Checking"
            )
            data.checking_account_mask = acct.get("mask")
        else:
            data.checking_account_name = data.checking_account_name or "Primary account"
        if best_id not in data.transaction_import_account_ids:
            data.transaction_import_account_ids.append(best_id)
        warnings.append(
            f"Primary account for bills set to {data.checking_account_name or best_id} "
            "(matches where your transactions are)."
        )

    return data, warnings