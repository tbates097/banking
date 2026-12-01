from __future__ import annotations

import logging
import statistics
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from plaid.api import plaid_api
from plaid.model.transactions_sync_request import TransactionsSyncRequest
from plaid.model.transactions_sync_request_options import TransactionsSyncRequestOptions

from app.account_reconcile import (
    depository_review_account_ids,
    is_linked_credit_card,
)
from app.plaid_accounts import has_depository_linked
from app.models import AppData, Cadence, PlaidItemRecord, StreamRecord, StreamRole, TransactionSnapshot
from app.stream_review import (
    account_display_label,
    merge_stream,
    normalize_merchant,
    parse_plaid_date,
    suggest_role,
)

log = logging.getLogger(__name__)


def _import_account_ids(data: AppData) -> set[str]:
    ids = set(data.transaction_import_account_ids or [])
    if data.checking_account_id:
        ids.add(data.checking_account_id)
    return ids


def credit_card_account_ids(data: AppData) -> set[str]:
    return {c.account_id for c in data.credit_cards if c.account_id}


def _bill_label_account_ids(data: AppData) -> set[str] | None:
    ids = [i for i in (data.bill_label_account_ids or []) if i]
    if not ids:
        return None
    cc = credit_card_account_ids(data)
    allowed = {i for i in ids if i not in cc}
    return allowed or None


def bill_review_transactions(data: AppData) -> list[TransactionSnapshot]:
    """Transactions shown in setup/review — checking/depository only, never card spend."""
    if (
        not data.bill_setup_complete
        and data.plaid_linked_accounts
        and not has_depository_linked(data)
    ):
        return []
    label_ids = _bill_label_account_ids(data)
    if label_ids is not None and not data.bill_setup_complete:
        return [
            t
            for t in data.transaction_cache
            if not t.account_id or t.account_id in label_ids
        ]
    if not data.bill_setup_complete:
        dep_ids = depository_review_account_ids(data)
        if dep_ids:
            dep_rows = [
                t
                for t in data.transaction_cache
                if not t.account_id or t.account_id in dep_ids
            ]
            if dep_rows:
                return dep_rows
    ch = checking_transactions(data)
    if ch:
        return ch
    if not data.bill_setup_complete:
        cc = credit_card_account_ids(data)
        non_cc = [
            t
            for t in data.transaction_cache
            if not t.account_id or t.account_id not in cc
        ]
        if non_cc:
            return non_cc
    return ch


def checking_transactions(data: AppData) -> list[TransactionSnapshot]:
    cc = credit_card_account_ids(data)
    ids = _import_account_ids(data)
    allowed = {i for i in ids if not is_linked_credit_card(data, i) and i not in cc}
    rows = (
        data.transaction_cache
        if not allowed
        else [
            t
            for t in data.transaction_cache
            if not t.account_id or t.account_id in allowed
        ]
    )
    return [
        t
        for t in rows
        if not t.account_id
        or (t.account_id not in cc and not is_linked_credit_card(data, t.account_id))
    ]


def _transaction_allowed(data: AppData, account_id: str | None) -> bool:
    ids = _import_account_ids(data)
    if not ids:
        return True
    if not account_id:
        return True
    return account_id in ids


def review_window_dates(today: date | None = None) -> tuple[date, date]:
    """First day of previous calendar month through today."""
    today = today or date.today()
    if today.month == 1:
        start = date(today.year - 1, 12, 1)
    else:
        start = date(today.year, today.month - 1, 1)
    return start, today


def transaction_review_window(data: AppData) -> tuple[date, date]:
    """Wider history during initial bill setup; two months after setup is done."""
    today = date.today()
    if not data.bill_setup_complete:
        start = today - timedelta(days=data.transactions_lookback_days)
        return start, today
    return review_window_dates(today)


def transaction_review_items(data: AppData) -> list[dict[str, Any]]:
    from app.bill_list import merchant_on_bill_list

    start, end = transaction_review_window(data)
    out: list[dict[str, Any]] = []
    for t in bill_review_transactions(data):
        pd = parse_plaid_date(t.date)
        if not pd or pd < start or pd > end:
            continue
        label = (t.merchant_name or t.name or "Unknown").strip()
        norm = normalize_merchant(label)
        if norm and any(
            norm == b or norm.startswith(b) for b in data.merchant_blocklist
        ):
            continue
        direction: Literal["inflow", "outflow"] = (
            "inflow" if t.amount < 0 else "outflow"
        )
        stored = data.merchant_roles.get(norm) if norm else None
        if data.bill_setup_complete:
            if merchant_on_bill_list(data, norm, label):
                continue
            if stored in ("bill", "income", "not_recurring"):
                continue
            if stored is not None:
                continue
        acct = t.account_id or data.checking_account_id
        out.append(
            {
                "transaction_id": t.transaction_id,
                "date": t.date,
                "amount": round(abs(t.amount), 2),
                "direction": direction,
                "display_name": label,
                "norm": norm or label.lower(),
                "account_id": acct,
                "account_label": account_display_label(data, acct),
                "merchant_role": stored,
                "needs_review": stored is None,
            }
        )
    out.sort(key=lambda x: (x["date"], x["display_name"]), reverse=True)
    return out


def unreviewed_transactions_count(data: AppData) -> int:
    return sum(1 for t in transaction_review_items(data) if t["needs_review"])


def review_diagnostics(data: AppData) -> dict[str, Any]:
    from app.account_reconcile import credit_card_cached_tx_counts
    from app.transaction_diagnostics import transaction_depth_diagnostics

    start, end = transaction_review_window(data)
    checking = bill_review_transactions(data)
    in_window = [
        t
        for t in checking
        if (pd := parse_plaid_date(t.date)) and start <= pd <= end
    ]
    groups_180 = group_merchants(
        checking,
        date.today() - timedelta(days=data.transactions_lookback_days),
    )
    skipped_cadence = 0
    skipped_few = 0
    for g in groups_180:
        if len(g.dates) < 2:
            skipped_few += 1
            continue
        if infer_cadence(g.dates) == "unknown":
            skipped_cadence += 1
    return {
        "bill_setup_complete": data.bill_setup_complete,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "lookback_days": data.transactions_lookback_days,
        "checking_transactions_cached": len(bill_review_transactions(data)),
        "checking_only_cached": len(checking_transactions(data)),
        "transactions_in_review_window": len(in_window),
        "unreviewed_in_window": unreviewed_transactions_count(data),
        "merchant_groups_lookback": len(groups_180),
        "groups_skipped_lt2_payments": skipped_few,
        "groups_skipped_unknown_cadence": skipped_cadence,
        "plaid_recurring_streams": sum(
            1 for s in data.streams.values() if s.plaid_status not in (None, "DISCOVERED")
        ),
        "checking_account_id": data.checking_account_id,
        "checking_account_name": data.checking_account_name,
        "transaction_import_accounts": len(data.transaction_import_account_ids or []),
        "last_transactions_sync_status": data.last_transactions_sync_status,
        "raw_cache_size": len(data.transaction_cache),
        "accounts_in_cache": sorted(
            {t.account_id for t in data.transaction_cache if t.account_id}
        ),
        "cached_tx_count_by_account": dict(
            Counter(t.account_id for t in data.transaction_cache if t.account_id)
        ),
        "credit_card_account_ids": sorted(credit_card_account_ids(data)),
        "cached_tx_count_by_card": credit_card_cached_tx_counts(data),
        "depository_review_account_ids": sorted(
            depository_review_account_ids(data)
        ),
        "bill_label_account_ids": list(data.bill_label_account_ids or []),
        "transaction_depth": transaction_depth_diagnostics(data),
    }


def _txn_dict(t: Any) -> dict[str, Any]:
    return t.to_dict() if hasattr(t, "to_dict") else dict(t)


def _run_transactions_sync_pass(
    client: plaid_api.PlaidApi,
    access: str,
    data: AppData,
    by_id: dict[str, TransactionSnapshot],
    *,
    cursor: str | None,
    with_days_requested: bool,
) -> tuple[str | None, dict[str, int], str | None, bool]:
    """One cursor walk. Returns (new_cursor, stats, status, success)."""
    stats = {"added": 0, "modified": 0, "removed": 0, "pages": 0}
    last_status: str | None = None
    options = None
    if with_days_requested:
        options = TransactionsSyncRequestOptions(
            days_requested=min(max(data.transactions_lookback_days, 90), 730)
        )
    for _ in range(500):
        req_kwargs: dict[str, Any] = {"access_token": access}
        if cursor:
            req_kwargs["cursor"] = cursor
        if options is not None:
            req_kwargs["options"] = options
        req = TransactionsSyncRequest(**req_kwargs)
        options = None
        try:
            resp = client.transactions_sync(req)
        except Exception:
            log.exception("transactions_sync failed")
            return cursor, stats, last_status, False

        resp_d = resp.to_dict() if hasattr(resp, "to_dict") else dict(resp)
        stats["pages"] += 1
        status = resp_d.get("transactions_update_status")
        if status is not None:
            last_status = str(status)
        batch = resp_d.get("added", []) + resp_d.get("modified", [])
        stats["added"] += len(resp_d.get("added", []))
        stats["modified"] += len(resp_d.get("modified", []))
        for raw in batch:
            d = _txn_dict(raw)
            tx = _plaid_tx_to_snapshot(d)
            if tx:
                by_id[tx.transaction_id] = tx
        removed_batch = resp_d.get("removed", [])
        stats["removed"] += len(removed_batch)
        for raw in removed_batch:
            d = _txn_dict(raw)
            tid = d.get("transaction_id")
            if tid and tid in by_id:
                del by_id[tid]

        next_cur = resp_d.get("next_cursor")
        if next_cur:
            cursor = str(next_cur)
        if not resp_d.get("has_more"):
            break
    return cursor, stats, last_status, True


def sync_transactions(
    client: plaid_api.PlaidApi,
    access: str,
    data: AppData,
    item: PlaidItemRecord | None = None,
) -> tuple[AppData, list[str]]:
    """Pull the full lookback window from Plaid each sync, then keep a local cache."""
    warnings: list[str] = []
    by_id = {t.transaction_id: t for t in data.transaction_cache}
    last_status: str | None = None

    cursor, sync_stats, last_status, ok = _run_transactions_sync_pass(
        client,
        access,
        data,
        by_id,
        cursor=None,
        with_days_requested=True,
    )
    added_total = sync_stats.get("added", 0)
    prev = dict(data.last_sync_transaction_stats or {})
    for key in ("added", "modified", "removed", "pages"):
        prev[key] = prev.get(key, 0) + sync_stats.get(key, 0)
    data.last_sync_transaction_stats = {
        **prev,
        "cache_size_after": 0,
        "status": last_status,
    }
    if not ok:
        warnings.append(
            "Transaction history sync failed; using cached transactions."
        )
    elif added_total == 0 and not by_id:
        warnings.append("No transactions returned — wait and Sync again if Plaid is still loading.")

    if cursor:
        if item:
            item.plaid_transactions_cursor = cursor
        else:
            data.plaid_transactions_cursor = cursor
    pruned = _prune_cache(
        list(by_id.values()), data.transactions_lookback_days
    )
    data.transaction_cache = pruned
    data.last_sync_transaction_stats["cache_size_after"] = len(pruned)
    if item:
        item.last_transactions_sync_status = last_status
    data.last_transactions_sync_status = last_status
    checking_count = len(checking_transactions(data))

    if checking_count:
        warnings.append(
            f"Loaded {checking_count} checking/depository transactions "
            f"({len(pruned)} total; Plaid added {added_total}, "
            f"modified {sync_stats.get('modified', 0)}, "
            f"{sync_stats.get('pages', 0)} pages, status {last_status or 'n/a'})."
        )
    elif pruned and not checking_count:
        accts = sorted({t.account_id for t in pruned if t.account_id})
        warnings.append(
            f"Imported {len(pruned)} transactions but none on your checking account "
            f"({data.checking_account_id or 'unknown'}). "
            f"Seen account ids: {', '.join(accts[:5]) or 'none'}."
        )
    elif added_total == 0:
        if last_status and "PENDING" in last_status.upper():
            warnings.append(
                "Plaid is still loading transaction history. Wait 1–3 minutes and Sync again."
            )
        else:
            warnings.append(
                f"No transactions imported (Plaid status: {last_status or 'unknown'}). "
                "Try reconnecting the bank."
            )
    return data, warnings


def _plaid_tx_to_snapshot(d: dict[str, Any]) -> TransactionSnapshot | None:
    tid = d.get("transaction_id")
    if not tid:
        return None
    amt = d.get("amount")
    if amt is None:
        return None
    dt = d.get("date") or d.get("authorized_date")
    if not dt:
        return None
    if isinstance(dt, date):
        ds = dt.isoformat()
    else:
        ds = str(dt)[:10]
    pfc = d.get("personal_finance_category") or {}
    pfc_detailed = pfc.get("detailed") or (
        "/".join(d.get("category") or []) if d.get("category") else None
    )
    pfc_primary = pfc.get("primary")
    if not pfc_primary and pfc_detailed:
        pfc_primary = pfc_detailed.split("/")[0] if "/" in pfc_detailed else pfc_detailed
    return TransactionSnapshot(
        transaction_id=tid,
        date=ds,
        amount=float(amt),
        merchant_name=d.get("merchant_name"),
        name=d.get("name") or "",
        account_id=d.get("account_id"),
        pending=bool(d.get("pending")),
        pfc_primary=pfc_primary,
        pfc_detailed=pfc_detailed,
    )


def _prune_cache(
    items: list[TransactionSnapshot], lookback_days: int
) -> list[TransactionSnapshot]:
    cutoff = (date.today() - timedelta(days=lookback_days)).isoformat()
    kept = [t for t in items if t.date >= cutoff and not t.pending]
    kept.sort(key=lambda t: t.date)
    return kept


@dataclass
class MerchantGroup:
    norm: str
    display_name: str
    direction: Literal["inflow", "outflow"]
    dates: list[date]
    amounts: list[float]
    sample_tx_ids: list[str]


def group_merchants(
    transactions: list[TransactionSnapshot], since: date
) -> list[MerchantGroup]:
    buckets: dict[tuple[str, str], MerchantGroup] = {}
    for t in transactions:
        pd = parse_plaid_date(t.date)
        if not pd or pd < since:
            continue
        label = t.merchant_name or t.name
        norm = normalize_merchant(label)
        if not norm:
            continue
        direction: Literal["inflow", "outflow"] = (
            "inflow" if t.amount < 0 else "outflow"
        )
        key = (norm, direction)
        if key not in buckets:
            buckets[key] = MerchantGroup(
                norm=norm,
                display_name=label or norm,
                direction=direction,
                dates=[],
                amounts=[],
                sample_tx_ids=[],
            )
        g = buckets[key]
        g.dates.append(pd)
        g.amounts.append(abs(t.amount))
        if len(g.sample_tx_ids) < 5:
            g.sample_tx_ids.append(t.transaction_id)
    out = list(buckets.values())
    for g in out:
        g.dates.sort()
    return out


def infer_cadence(dates: list[date]) -> Cadence:
    if len(dates) < 2:
        return "unknown"
    gaps = [
        (dates[i] - dates[i - 1]).days for i in range(1, len(dates))
    ]
    if not gaps:
        return "unknown"
    med = statistics.median(gaps)
    if len(dates) >= 3:
        days = [d.day for d in dates]
        if max(days) - min(days) <= 3 and med > 20:
            return "monthly"
    if 12 <= med <= 16:
        return "biweekly"
    if 5 <= med <= 9:
        return "weekly"
    if 25 <= med <= 35:
        return "monthly"
    if 13 <= med <= 17:
        return "biweekly"
    return "unknown"


def _stream_exists_for_merchant(data: AppData, norm: str, direction: str) -> bool:
    for s in data.streams.values():
        sm = normalize_merchant(s.merchant_name or s.description)
        if sm == norm and s.direction == direction:
            return True
    return False


def discover_stream_candidates(data: AppData) -> AppData:
    since = date.today() - timedelta(days=data.transactions_lookback_days)
    groups = group_merchants(checking_transactions(data), since)
    min_hits = 2
    for g in groups:
        if len(g.dates) < min_hits:
            continue
        if _stream_exists_for_merchant(data, g.norm, g.direction):
            continue
        norm = g.norm
        if norm and any(
            norm == b or norm.startswith(b) for b in data.merchant_blocklist
        ):
            continue
        cadence = infer_cadence(g.dates)
        if cadence == "unknown" and g.direction == "outflow" and len(g.dates) >= 2:
            cadence = "monthly"
        elif cadence == "unknown":
            continue
        avg_amt = statistics.mean(g.amounts)
        last = g.dates[-1]
        sid = f"discovered:{g.direction}:{norm}"
        suggestion = suggest_role(
            g.direction, None, g.display_name, data.merchant_blocklist
        )
        stored_role = data.merchant_roles.get(norm)
        role: StreamRole = "unclassified"
        review_status = "auto_suggested"
        needs_review = True
        user_confirmed = False
        if stored_role in ("bill", "income", "not_recurring"):
            role = stored_role
            review_status = "confirmed"
            needs_review = False
            user_confirmed = True
        elif suggestion:
            pass
        inc = StreamRecord(
            stream_id=sid,
            account_id=data.checking_account_id,
            direction=g.direction,
            description=g.display_name,
            merchant_name=g.display_name,
            amount=round(avg_amt, 2),
            average_amount=round(avg_amt, 2),
            frequency=cadence,
            next_date=last,
            last_date=last,
            role=role,
            review_status=review_status,
            suggested_role=suggestion,
            needs_review=needs_review,
            user_confirmed=user_confirmed,
            plaid_status="DISCOVERED",
            is_active=True,
        )
        data.streams[sid] = merge_stream(
            data.streams.get(sid),
            inc,
            data.merchant_blocklist,
            heuristics_enabled=data.bill_setup_complete,
        )
    return data


def apply_merchant_roles(data: AppData) -> AppData:
    for s in data.streams.values():
        norm = normalize_merchant(s.merchant_name or s.description)
        if not norm:
            continue
        stored = data.merchant_roles.get(norm)
        if not stored:
            continue
        if stored in ("not_recurring", "ignored"):
            s.role = stored
            s.review_status = "confirmed"
            s.needs_review = False
            s.user_confirmed = True
        elif stored in ("bill", "income"):
            s.role = stored
            s.review_status = "confirmed"
            s.needs_review = False
            s.user_confirmed = True
    return data


def merchant_review_items(data: AppData) -> list[dict[str, Any]]:
    since = date.today() - timedelta(days=data.transactions_lookback_days)
    groups = group_merchants(checking_transactions(data), since)
    out: list[dict[str, Any]] = []
    for g in groups:
        if len(g.dates) < 2:
            continue
        norm = g.norm
        if norm in data.merchant_roles:
            continue
        if any(norm == b or norm.startswith(b) for b in data.merchant_blocklist):
            continue
        cadence = infer_cadence(g.dates)
        avg_amt = statistics.mean(g.amounts) if g.amounts else 0.0
        recent = [d.isoformat() for d in g.dates[-3:]]
        sid = f"discovered:{g.direction}:{norm}"
        stream = data.streams.get(sid)
        needs = True
        if stream and not stream.needs_review and stream.review_status == "confirmed":
            needs = False
        if stream and stream.role in ("not_recurring", "ignored"):
            continue
        if not needs and stream:
            continue
        suggestion = suggest_role(
            g.direction, None, g.display_name, data.merchant_blocklist
        )
        acct_id = data.checking_account_id
        out.append(
            {
                "norm": norm,
                "display_name": g.display_name,
                "direction": g.direction,
                "cadence": cadence,
                "average_amount": round(avg_amt, 2),
                "count": len(g.dates),
                "recent_dates": recent,
                "suggested_role": suggestion or stream.suggested_role if stream else suggestion,
                "stream_id": stream.stream_id if stream else sid,
                "needs_review": needs,
                "account_id": acct_id,
                "account_label": account_display_label(data, acct_id),
            }
        )
    out.sort(key=lambda x: (-x["average_amount"], x["display_name"]))
    return out


def apply_merchant_patch(
    data: AppData, norm: str, role: StreamRole
) -> tuple[AppData, StreamRecord | None]:
    data.merchant_roles[norm] = role
    rec: StreamRecord | None = None
    for s in data.streams.values():
        sm = normalize_merchant(s.merchant_name or s.description)
        if sm == norm:
            rec = s
            break
    if rec is None:
        since = date.today() - timedelta(days=data.transactions_lookback_days)
        for g in group_merchants(checking_transactions(data), since):
            if g.norm != norm:
                continue
            cadence = infer_cadence(g.dates)
            sid = f"discovered:{g.direction}:{norm}"
            rec = StreamRecord(
                stream_id=sid,
                direction=g.direction,
                description=g.display_name,
                merchant_name=g.display_name,
                amount=round(statistics.mean(g.amounts), 2),
                average_amount=round(statistics.mean(g.amounts), 2),
                frequency=cadence,
                next_date=g.dates[-1],
                last_date=g.dates[-1],
                role=role,
                review_status="confirmed",
                needs_review=False,
                user_confirmed=True,
            )
            data.streams[sid] = rec
            break
    if rec:
        rec.role = role
        rec.review_status = "confirmed"
        rec.needs_review = False
        rec.user_confirmed = True
        data.streams[rec.stream_id] = rec
    return data, rec