from __future__ import annotations

from app.account_reconcile import credit_card_account_aliases
from app.models import AppData, TransactionSnapshot
from app.transaction_discovery import _prune_cache, checking_transactions


def _credit_account_ids(data: AppData) -> set[str]:
    return set(credit_card_account_aliases(data))


def merge_card_metrics_archive(data: AppData) -> AppData:
    """Upsert credit-card txs from latest Sync into a 24-month rolling archive for Metrics."""
    credit_aids = _credit_account_ids(data)
    if not credit_aids:
        data.card_metrics_archive = _prune_cache(
            data.card_metrics_archive, data.transactions_lookback_days
        )
        return data
    by_id = {t.transaction_id: t for t in data.card_metrics_archive}
    for t in data.transaction_cache:
        if t.account_id and t.account_id in credit_aids:
            by_id[t.transaction_id] = t
    data.card_metrics_archive = _prune_cache(
        list(by_id.values()), data.transactions_lookback_days
    )
    return data


def seed_card_metrics_archive_from_cache(data: AppData) -> AppData:
    if data.card_metrics_archive:
        return data
    credit_aids = _credit_account_ids(data)
    if not credit_aids:
        return data
    picked = [
        t
        for t in data.transaction_cache
        if t.account_id and t.account_id in credit_aids
    ]
    if picked:
        data.card_metrics_archive = _prune_cache(picked, data.transactions_lookback_days)
    return data


def metrics_transaction_feed(data: AppData) -> list[TransactionSnapshot]:
    """Checking from current Plaid cache; cards from archive merged with latest sync."""
    credit_aids = _credit_account_ids(data)
    checking_ids = {t.account_id for t in checking_transactions(data) if t.account_id}
    card_by_id: dict[str, TransactionSnapshot] = {
        t.transaction_id: t for t in data.card_metrics_archive
    }
    for t in data.transaction_cache:
        if t.account_id and t.account_id in credit_aids:
            card_by_id[t.transaction_id] = t
    checking_rows = [
        t
        for t in data.transaction_cache
        if t.account_id in checking_ids and t.account_id not in credit_aids
    ]
    return list(card_by_id.values()) + checking_rows