from __future__ import annotations

from datetime import datetime, timezone

from app.models import AppData, PlaidItemRecord
from app.store import encrypt_token


def bank_linked(data: AppData) -> bool:
    ensure_plaid_items(data)
    return len(data.plaid_items) > 0


def ensure_plaid_items(data: AppData) -> None:
    if data.plaid_items:
        sync_legacy_fields(data)
        return
    if data.plaid_access_token_enc and data.plaid_item_id:
        data.plaid_items = [
            PlaidItemRecord(
                item_id=data.plaid_item_id,
                access_token_enc=data.plaid_access_token_enc,
                plaid_transactions_cursor=data.plaid_transactions_cursor,
                last_transactions_sync_status=data.last_transactions_sync_status,
            )
        ]
    sync_legacy_fields(data)


def sync_legacy_fields(data: AppData) -> None:
    """Keep single-item fields aligned with primary Plaid item for older clients."""
    if not data.plaid_items:
        data.plaid_access_token_enc = None
        data.plaid_item_id = None
        return
    primary = data.plaid_items[0]
    data.plaid_access_token_enc = primary.access_token_enc
    data.plaid_item_id = primary.item_id
    data.plaid_transactions_cursor = primary.plaid_transactions_cursor
    data.last_transactions_sync_status = primary.last_transactions_sync_status


def find_item(data: AppData, item_id: str) -> PlaidItemRecord | None:
    ensure_plaid_items(data)
    for item in data.plaid_items:
        if item.item_id == item_id:
            return item
    return None


def append_plaid_item(
    data: AppData,
    access_token: str,
    item_id: str,
    *,
    institution_name: str = "",
) -> AppData:
    ensure_plaid_items(data)
    enc = encrypt_token(access_token)
    for item in data.plaid_items:
        if item.item_id == item_id:
            item.access_token_enc = enc
            if institution_name:
                item.institution_name = institution_name
            sync_legacy_fields(data)
            return data
    data.plaid_items.append(
        PlaidItemRecord(
            item_id=item_id,
            access_token_enc=enc,
            institution_name=institution_name or f"Bank {len(data.plaid_items) + 1}",
            linked_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    sync_legacy_fields(data)
    return data


def replace_plaid_items(
    data: AppData,
    access_token: str,
    item_id: str,
    *,
    institution_name: str = "",
) -> AppData:
    enc = encrypt_token(access_token)
    data.plaid_items = [
        PlaidItemRecord(
            item_id=item_id,
            access_token_enc=enc,
            institution_name=institution_name or "Bank",
            linked_at=datetime.now(timezone.utc).isoformat(),
        )
    ]
    data.plaid_transactions_cursor = None
    sync_legacy_fields(data)
    return data


def clear_item_cursors(data: AppData) -> None:
    ensure_plaid_items(data)
    for item in data.plaid_items:
        item.plaid_transactions_cursor = None
    data.plaid_transactions_cursor = None


def institution_rows(data: AppData) -> list[dict]:
    ensure_plaid_items(data)
    rows: list[dict] = []
    acct_counts: dict[str, int] = {}
    for acct in data.plaid_linked_accounts:
        iid = acct.plaid_item_id or data.plaid_item_id or ""
        if iid:
            acct_counts[iid] = acct_counts.get(iid, 0) + 1
    for item in data.plaid_items:
        rows.append(
            {
                "item_id": item.item_id,
                "institution_name": item.institution_name or "Connected bank",
                "linked_at": item.linked_at,
                "accounts_linked": acct_counts.get(item.item_id, 0),
                "last_transactions_sync_status": item.last_transactions_sync_status,
            }
        )
    return rows