from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from app.credit_cards import is_credit_account
from app.models import AppData, PlaidLinkedAccount
from app.plaid_items import bank_linked, ensure_plaid_items, institution_rows


def remember_plaid_account_metadata(
    data: AppData, balance_accounts: list[dict[str, Any]] | None = None
) -> None:
    """Persist mask/name per Plaid account_id so relinked ids still map to cards."""
    if balance_accounts:
        for acct in balance_accounts:
            aid = acct.get("account_id")
            if not aid:
                continue
            mask = acct.get("mask")
            if mask:
                data.plaid_account_masks[aid] = str(mask)
            name = acct.get("official_name") or acct.get("name")
            if name:
                data.plaid_account_names[aid] = str(name)
    for card in data.credit_cards:
        if card.account_id and card.mask:
            data.plaid_account_masks[card.account_id] = card.mask
        if card.account_id and card.name:
            data.plaid_account_names[card.account_id] = card.name
    for la in data.plaid_linked_accounts:
        if la.mask:
            data.plaid_account_masks[la.account_id] = la.mask
        if la.name and la.name != "Account":
            data.plaid_account_names[la.account_id] = la.name


def refresh_plaid_linked_accounts(
    data: AppData,
    balance_accounts: list[dict[str, Any]],
    *,
    plaid_item_id: str | None = None,
    account_item_map: dict[str, str] | None = None,
) -> None:
    old_by_id = {a.account_id: a for a in data.plaid_linked_accounts}
    tx_counts = Counter(
        t.account_id for t in data.transaction_cache if t.account_id
    )
    by_id = {a["account_id"]: a for a in balance_accounts if a.get("account_id")}
    seen: set[str] = set()
    rows: list[PlaidLinkedAccount] = []

    for acct in balance_accounts:
        aid = acct.get("account_id")
        if not aid:
            continue
        seen.add(aid)
        prev = old_by_id.get(aid)
        rows.append(
            PlaidLinkedAccount(
                account_id=aid,
                name=acct.get("official_name") or acct.get("name") or "Account",
                mask=acct.get("mask"),
                type=(acct.get("type") or "").lower(),
                subtype=(acct.get("subtype") or "").lower() or None,
                txs_cached=tx_counts.get(aid, 0),
                plaid_item_id=(
                    (account_item_map or {}).get(aid)
                    or plaid_item_id
                    or (prev.plaid_item_id if prev else None)
                ),
            )
        )

    for aid, count in tx_counts.items():
        if aid in seen:
            continue
        prev = old_by_id.get(aid)
        typ = data.plaid_account_types.get(aid, "")
        if prev and (prev.type or "").lower() == "credit":
            typ = "credit"
        rows.append(
            PlaidLinkedAccount(
                account_id=aid,
                name=prev.name if prev and prev.name != "Account" else "Account",
                mask=prev.mask if prev else None,
                type=typ,
                subtype=prev.subtype if prev else None,
                txs_cached=count,
                plaid_item_id=prev.plaid_item_id if prev else plaid_item_id,
            )
        )

    data.plaid_linked_accounts = rows
    data.last_plaid_sync_at = datetime.now(timezone.utc).isoformat()
    remember_plaid_account_metadata(data, balance_accounts)

    if not data.bill_label_account_ids and not data.bill_setup_complete:
        data.bill_label_account_ids = default_bill_label_account_ids(data, rows)


def has_depository_linked(data: AppData) -> bool:
    cc = {c.account_id for c in data.credit_cards if c.account_id}
    return any(
        a.type == "depository" and a.account_id not in cc
        for a in data.plaid_linked_accounts
    )


def default_bill_label_account_ids(
    data: AppData, rows: list[PlaidLinkedAccount] | None = None
) -> list[str]:
    rows = rows if rows is not None else data.plaid_linked_accounts
    cc = {c.account_id for c in data.credit_cards if c.account_id}
    out: list[str] = []
    for acct in rows:
        if acct.account_id in cc:
            continue
        if acct.type == "depository":
            out.append(acct.account_id)
            continue
        if data.plaid_account_types.get(acct.account_id) == "depository":
            out.append(acct.account_id)
    return out


def validate_bill_account_alignment(data: AppData) -> list[str]:
    """Ensure saved checking/label/import ids match cached transaction account ids."""
    from app.account_reconcile import is_linked_credit_card

    warnings: list[str] = []
    cached = {t.account_id for t in data.transaction_cache if t.account_id}
    if not cached:
        return warnings

    cc = {c.account_id for c in data.credit_cards if c.account_id}
    linked_dep = {
        a.account_id
        for a in data.plaid_linked_accounts
        if a.type == "depository" and a.account_id not in cc
    }

    if data.checking_account_id and is_linked_credit_card(
        data, data.checking_account_id
    ):
        data.checking_account_id = None
        data.checking_account_name = None
        data.checking_account_mask = None
        warnings.append(
            "Cleared credit card set as primary checking — pick a depository account "
            "under Connected accounts."
        )

    if (
        data.checking_account_id
        and data.checking_account_id not in cached
        and linked_dep
        and data.checking_account_id not in linked_dep
    ):
        data.checking_account_id = None
        data.checking_account_name = None
        data.checking_account_mask = None
        warnings.append(
            "Primary checking account had no transactions in cache — choose accounts "
            "for your bill list under Connected accounts."
        )

    if data.bill_label_account_ids:
        data.bill_label_account_ids = [
            i
            for i in data.bill_label_account_ids
            if i in linked_dep or i in cached
        ]

    review_ids = set(data.bill_label_account_ids or [])
    if not review_ids:
        review_ids = linked_dep or set(data.transaction_import_account_ids or [])
        review_ids -= cc

    if review_ids and cached and not cached.intersection(review_ids):
        acct_list = ", ".join(sorted(cached)[:3])
        warnings.append(
            "Transaction cache is on different account(s) than your bill-list accounts "
            f"({acct_list}). Under Connected accounts, check the checking account(s) "
            "with cached transactions, then sync again."
        )
        if data.checking_account_id and data.checking_account_id not in cached:
            data.checking_account_id = None
            data.checking_account_name = None
            data.checking_account_mask = None

    data.transaction_import_account_ids = [
        i
        for i in (data.transaction_import_account_ids or [])
        if i and not is_linked_credit_card(data, i)
    ]

    return warnings


def sync_freshness(data: AppData) -> dict[str, Any]:
    stale = True
    label = "Not synced yet"
    if data.last_plaid_sync_at:
        try:
            ts = datetime.fromisoformat(
                data.last_plaid_sync_at.replace("Z", "+00:00")
            )
            age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
            stale = age_h > 36
            label = (
                f"Last sync {int(age_h)}h ago"
                if age_h < 48
                else f"Last sync {int(age_h // 24)}d ago"
            )
        except ValueError:
            label = "Sync time unknown"
    hist = data.last_transactions_sync_status or ""
    if hist and hist != "HISTORICAL_UPDATE_COMPLETE":
        stale = True
        label = f"{label} · Plaid: {hist}"
    elif hist:
        label = f"{label} · {hist}"
    return {
        "stale": stale,
        "label": label,
        "last_plaid_sync_at": data.last_plaid_sync_at,
        "last_transactions_sync_status": data.last_transactions_sync_status,
        "bank_connected": bank_linked(data),
    }


def linked_accounts_payload(data: AppData) -> dict[str, Any]:
    from app.account_reconcile import (
        credit_card_account_aliases,
        credit_card_cached_tx_counts,
    )

    ensure_plaid_items(data)
    checking = data.checking_account_id
    accounts = []
    cc_ids = {c.account_id for c in data.credit_cards if c.account_id}
    aliases = credit_card_account_aliases(data)
    per_card_txs = credit_card_cached_tx_counts(data)
    for acct in data.plaid_linked_accounts:
        is_credit = (
            acct.type == "credit"
            or is_credit_account(
                {
                    "type": acct.type,
                    "subtype": acct.subtype or "",
                }
            )
            or acct.account_id in cc_ids
        )
        canon = aliases.get(acct.account_id)
        if (
            is_credit
            and canon
            and canon in cc_ids
            and acct.account_id not in cc_ids
        ):
            continue
        direct = acct.txs_cached
        total = direct
        if acct.account_id in cc_ids:
            total = per_card_txs.get(acct.account_id, direct)
        accounts.append(
            {
                "account_id": acct.account_id,
                "name": acct.name,
                "mask": acct.mask,
                "type": acct.type,
                "subtype": acct.subtype,
                "txs_cached": total,
                "txs_cached_direct": direct,
                "txs_cached_total": total if total != direct else direct,
                "is_credit": is_credit,
                "is_checking": acct.account_id == checking,
                "bill_label_enabled": acct.account_id
                in (data.bill_label_account_ids or []),
                "plaid_item_id": acct.plaid_item_id,
            }
        )
    fresh = sync_freshness(data)
    institutions = institution_rows(data)
    return {
        **fresh,
        "accounts": accounts,
        "checking_account_id": checking,
        "bill_label_account_ids": list(data.bill_label_account_ids or []),
        "has_depository_account": has_depository_linked(data),
        "institutions": institutions,
        "multi_bank": len(data.plaid_items) > 1,
        "item_count": len(data.plaid_items),
        "link_actions": {
            "update_accounts": bank_linked(data),
            "add_institution": True,
            "replace_institution": bank_linked(data),
        },
        "hub_version": 2,
    }