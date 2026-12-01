from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from typing import Any

from app.account_reconcile import (
    credit_card_account_aliases,
    credit_card_cached_tx_counts,
    credit_card_history_gap,
)
from app.config import get_settings
from app.models import AppData
from app.stream_review import parse_plaid_date
from app.transaction_discovery import credit_card_account_ids


def _span_days(dates: list[date]) -> int:
    if len(dates) < 2:
        return 0
    return (max(dates) - min(dates)).days


def account_cache_depth(data: AppData) -> list[dict[str, Any]]:
    by_acct: dict[str, list[date]] = defaultdict(list)
    positive: Counter[str] = Counter()
    for t in data.transaction_cache:
        if not t.account_id:
            continue
        pd = parse_plaid_date(t.date)
        if pd:
            by_acct[t.account_id].append(pd)
        if t.amount > 0:
            positive[t.account_id] += 1
    aliases = credit_card_account_aliases(data)
    rows: list[dict[str, Any]] = []
    for aid, dates in sorted(by_acct.items()):
        rows.append(
            {
                "account_id": aid,
                "txn_count": sum(1 for t in data.transaction_cache if t.account_id == aid),
                "positive_count": positive[aid],
                "date_min": min(dates).isoformat() if dates else None,
                "date_max": max(dates).isoformat() if dates else None,
                "span_days": _span_days(dates),
                "mask": data.plaid_account_masks.get(aid),
                "name": data.plaid_account_names.get(aid),
                "canonical_card_id": aliases.get(aid),
            }
        )
    return rows


def planner_card_depth(data: AppData) -> list[dict[str, Any]]:
    aliases = credit_card_account_aliases(data)
    alias_ids: dict[str, set[str]] = defaultdict(set)
    for aid, canon in aliases.items():
        alias_ids[canon].add(aid)
    per_card_counts = credit_card_cached_tx_counts(data)
    rows: list[dict[str, Any]] = []
    for card in data.credit_cards:
        if not card.account_id:
            continue
        aids = alias_ids.get(card.account_id, {card.account_id})
        dates: list[date] = []
        for t in data.transaction_cache:
            if t.account_id in aids:
                pd = parse_plaid_date(t.date)
                if pd:
                    dates.append(pd)
        direct = sum(1 for t in data.transaction_cache if t.account_id == card.account_id)
        rows.append(
            {
                "account_id": card.account_id,
                "label": card.name,
                "mask": card.mask,
                "txn_count_total": per_card_counts.get(card.account_id, direct),
                "txn_count_on_current_id": direct,
                "linked_account_ids": sorted(aids),
                "date_min": min(dates).isoformat() if dates else None,
                "date_max": max(dates).isoformat() if dates else None,
                "span_days": _span_days(dates),
            }
        )
    return rows


def metrics_funnel(data: AppData) -> dict[str, Any]:
    from app.spending_metrics import enriched_spending_rows

    aliases = credit_card_account_aliases(data)
    card_aids = set(aliases)
    raw = 0
    raw_purchases = 0
    for t in data.transaction_cache:
        if t.account_id and t.account_id in card_aids and not t.pending:
            raw += 1
            if t.amount > 0:
                raw_purchases += 1
    enriched = enriched_spending_rows(data)
    credit_rows = [r for r in enriched if r["source"] == "credit_card"]
    return {
        "raw_on_card_accounts": raw,
        "raw_positive_on_card_accounts": raw_purchases,
        "metrics_credit_card_rows": len(credit_rows),
        "dropped_by_classification": max(0, raw_purchases - len(credit_rows)),
    }


def sync_depth_summary_line(data: AppData) -> str:
    depth = transaction_depth_diagnostics(data)
    env = depth.get("plaid_env", "?")
    st = depth.get("last_transactions_sync_status") or "n/a"
    stats = depth.get("last_sync_transaction_stats") or {}
    parts = [
        f"Plaid {env}",
        f"status {st}",
        f"+{stats.get('added', 0)} txs",
        f"{stats.get('pages', 0)} pages",
    ]
    for card in depth.get("planner_card_depth") or []:
        label = card.get("label") or "Card"
        mask = card.get("mask") or "?"
        total = card.get("txn_count_total", 0)
        direct = card.get("txn_count_on_current_id", 0)
        span = card.get("span_days", 0)
        mo = round(span / 30) if span else 0
        if total != direct:
            parts.append(f"{label} ···{mask} {total} tx ({direct} on link, ~{mo} mo)")
        else:
            parts.append(f"{label} ···{mask} {total} tx (~{mo} mo)")
    gap = depth.get("card_history") or {}
    if gap.get("gap_days", 0) >= 60:
        parts.append(
            f"card ~{round(gap.get('card_span_days', 0) / 30)} mo vs checking "
            f"~{round(gap.get('checking_span_days', 0) / 30)} mo"
        )
    unmapped = gap.get("unmapped_credit_like_accounts") or []
    if unmapped:
        parts.append(f"{len(unmapped)} unmapped credit account id(s) in cache")
    return " · ".join(parts)


def transaction_depth_diagnostics(data: AppData) -> dict[str, Any]:
    return {
        "plaid_env": get_settings().plaid_env,
        "lookback_days": data.transactions_lookback_days,
        "last_transactions_sync_status": data.last_transactions_sync_status,
        "last_sync_transaction_stats": data.last_sync_transaction_stats or {},
        "account_cache_depth": account_cache_depth(data),
        "planner_card_depth": planner_card_depth(data),
        "credit_card_aliases": credit_card_account_aliases(data),
        "metrics_funnel": metrics_funnel(data),
        "card_history": credit_card_history_gap(data),
        "credit_card_account_ids": sorted(credit_card_account_ids(data)),
    }