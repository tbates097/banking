from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

from app.credit_cards import is_credit_account
from app.models import AppData
from app.stream_review import normalize_merchant, parse_plaid_date


def _credit_card_account_ids(data: AppData) -> set[str]:
    return {c.account_id for c in data.credit_cards if c.account_id}


def _checking_related_account_ids(data: AppData) -> set[str]:
    ids: set[str] = set()
    if data.checking_account_id:
        ids.add(data.checking_account_id)
    ids.update(i for i in (data.transaction_import_account_ids or []) if i)
    ids.update(i for i in (data.bill_label_account_ids or []) if i)
    return ids


def _account_looks_like_credit(data: AppData, aid: str) -> bool:
    if data.plaid_account_types.get(aid) == "credit":
        return True
    for la in data.plaid_linked_accounts:
        if la.account_id == aid and (la.type or "").lower() == "credit":
            return True
    if aid in data.plaid_account_masks:
        masks = {c.mask for c in data.credit_cards if c.mask}
        if data.plaid_account_masks[aid] in masks:
            return True
    txs = [t for t in data.transaction_cache if t.account_id == aid]
    if len(txs) < 3:
        return False
    pos = sum(1 for t in txs if t.amount > 0)
    neg = sum(1 for t in txs if t.amount < 0)
    payroll = sum(1 for t in txs if t.amount < -PAYROLL_INFLOW_MIN)
    return payroll == 0 and pos >= neg and pos >= 3


def _merchant_overlap_score(
    data: AppData, orphan_id: str, card_id: str
) -> int:
    orphan_norms = {
        normalize_merchant(t.merchant_name or t.name)
        for t in data.transaction_cache
        if t.account_id == orphan_id
    }
    card_norms = {
        normalize_merchant(t.merchant_name or t.name)
        for t in data.transaction_cache
        if t.account_id == card_id
    }
    orphan_norms.discard("")
    card_norms.discard("")
    return len(orphan_norms & card_norms)


def _assign_orphan_credit_accounts(
    data: AppData, aliases: dict[str, str], by_mask: dict[str, str]
) -> None:
    checking = _checking_related_account_ids(data)
    cached_ids = {t.account_id for t in data.transaction_cache if t.account_id}
    for aid in cached_ids:
        if aid in aliases or aid in checking:
            continue
        if not _account_looks_like_credit(data, aid):
            continue
        mask = data.plaid_account_masks.get(aid)
        if mask and mask in by_mask:
            aliases[aid] = by_mask[mask]
            continue
        best_card: str | None = None
        best_score = 0
        for card in data.credit_cards:
            if not card.account_id:
                continue
            score = _merchant_overlap_score(data, aid, card.account_id)
            if score > best_score:
                best_score = score
                best_card = card.account_id
        if best_card and best_score >= 2:
            aliases[aid] = best_card


def credit_card_account_aliases(data: AppData) -> dict[str, str]:
    """Map Plaid credit account_ids (including pre-relink ids) → active planner card id."""
    cards = [c for c in data.credit_cards if c.account_id]
    aliases: dict[str, str] = {c.account_id: c.account_id for c in cards}
    if not cards:
        return aliases

    by_mask: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for c in cards:
        if c.mask:
            by_mask[c.mask] = c.account_id
        key = normalize_merchant(c.name)
        if key:
            by_name[key] = c.account_id

    for aid, mask in data.plaid_account_masks.items():
        if mask and mask in by_mask and aid not in aliases:
            aliases[aid] = by_mask[mask]

    def link(aid: str, mask: str | None, name: str, acct_type: str) -> None:
        if not aid or aid in aliases:
            return
        is_cr = acct_type == "credit" or data.plaid_account_types.get(aid) == "credit"
        if mask and mask in by_mask:
            aliases[aid] = by_mask[mask]
            return
        if not is_cr:
            return
        if mask and mask in by_mask:
            aliases[aid] = by_mask[mask]
            return
        la_key = normalize_merchant(name)
        if la_key and la_key in by_name:
            aliases[aid] = by_name[la_key]
            return
        for card_key, cid in by_name.items():
            if card_key and la_key and (card_key in la_key or la_key in card_key):
                aliases[aid] = cid
                return

    for la in data.plaid_linked_accounts:
        mask = la.mask or data.plaid_account_masks.get(la.account_id)
        name = la.name if la.name != "Account" else data.plaid_account_names.get(
            la.account_id, la.name
        )
        link(la.account_id, mask, name or "", la.type or "")
        if mask and mask in by_mask and la.account_id not in aliases:
            aliases[la.account_id] = by_mask[mask]

    for aid, typ in list(data.plaid_account_types.items()):
        if typ != "credit" or aid in aliases:
            continue
        mask = data.plaid_account_masks.get(aid)
        name = data.plaid_account_names.get(aid, "")
        link(aid, mask, name, "credit")

    _assign_orphan_credit_accounts(data, aliases, by_mask)
    return aliases


def spending_history_span_days(
    data: AppData, account_ids: set[str], *, positive_only: bool = False
) -> int:
    dates: list[date] = []
    for t in data.transaction_cache:
        if not t.account_id or t.account_id not in account_ids:
            continue
        if positive_only and t.amount <= 0:
            continue
        pd = parse_plaid_date(t.date)
        if pd:
            dates.append(pd)
    if len(dates) < 2:
        return 0 if not dates else 0
    return (max(dates) - min(dates)).days


def credit_card_history_gap(data: AppData) -> dict[str, Any]:
    """Compare checking vs card purchase depth for metrics / sync hints."""
    from app.transaction_discovery import checking_transactions

    checking_ids = {t.account_id for t in checking_transactions(data) if t.account_id}
    aliases = credit_card_account_aliases(data)
    card_purchase_ids = set(aliases)
    chk_days = spending_history_span_days(data, checking_ids)
    card_days = spending_history_span_days(
        data, card_purchase_ids, positive_only=True
    )
    unmapped: list[dict[str, Any]] = []
    checking = _checking_related_account_ids(data)
    for aid in {t.account_id for t in data.transaction_cache if t.account_id}:
        if aid in aliases or aid in checking:
            continue
        if _account_looks_like_credit(data, aid):
            span = spending_history_span_days(data, {aid}, positive_only=True)
            unmapped.append(
                {
                    "account_id": aid,
                    "mask": data.plaid_account_masks.get(aid),
                    "txs": sum(1 for t in data.transaction_cache if t.account_id == aid),
                    "span_days": span,
                }
            )
    return {
        "checking_span_days": chk_days,
        "card_span_days": card_days,
        "gap_days": max(0, chk_days - card_days),
        "unmapped_credit_like_accounts": unmapped,
    }


def credit_card_cached_tx_counts(data: AppData) -> dict[str, int]:
    """Planner card account_id → transaction count across all aliased Plaid ids."""
    aliases = credit_card_account_aliases(data)
    counts = Counter(
        t.account_id for t in data.transaction_cache if t.account_id
    )
    per_card: dict[str, int] = {}
    for aid, n in counts.items():
        canon = aliases.get(aid)
        if not canon:
            continue
        per_card[canon] = per_card.get(canon, 0) + n
    return per_card


def needs_transaction_history_backfill(data: AppData) -> bool:
    gap = credit_card_history_gap(data)
    if gap["gap_days"] < 60:
        return False
    if gap["checking_span_days"] < 120:
        return False
    card_days = gap["card_span_days"]
    for u in gap["unmapped_credit_like_accounts"]:
        if u.get("span_days", 0) > card_days + 30:
            return False
    return card_days < gap["checking_span_days"] - 45


def is_linked_credit_card(data: AppData, account_id: str | None) -> bool:
    """Credit card accounts from Plaid/manual list — used to exclude tx review rows."""
    if not account_id:
        return False
    if account_id in _credit_card_account_ids(data):
        return True
    return account_id in credit_card_account_aliases(data)


def is_account_credit(data: AppData, account_id: str | None) -> bool:
    """Reconcile/import only: linked card, or Plaid-typed credit when also linked."""
    return is_linked_credit_card(data, account_id)


def heal_plaid_account_types(data: AppData) -> None:
    """Keep credit typing for planner cards and legacy Plaid credit account ids."""
    aliases = credit_card_account_aliases(data)
    cached = {t.account_id for t in data.transaction_cache if t.account_id}
    for aid in cached:
        if aid in aliases:
            data.plaid_account_types[aid] = "credit"
        elif (
            aid not in _credit_card_account_ids(data)
            and data.plaid_account_types.get(aid) == "credit"
        ):
            data.plaid_account_types[aid] = "depository"


PAYROLL_INFLOW_MIN = 400.0


def _payroll_inflow_stats(
    data: AppData,
) -> tuple[Counter[str], Counter[str]]:
    """Plaid checking: large negative amounts are deposits; on cards they are usually payments."""
    counts: Counter[str] = Counter()
    sums: Counter[str] = Counter()
    for t in data.transaction_cache:
        if t.account_id and t.amount < -PAYROLL_INFLOW_MIN:
            counts[t.account_id] += 1
            sums[t.account_id] += abs(t.amount)
    return counts, sums


def depository_review_account_ids(data: AppData) -> set[str]:
    cc = _credit_card_account_ids(data)
    cached = {t.account_id for t in data.transaction_cache if t.account_id}
    ids = {
        aid
        for aid in cached
        if aid not in cc and data.plaid_account_types.get(aid) != "credit"
    }
    if ids:
        return ids
    if not cached:
        return set()

    payroll_counts, payroll_sums = _payroll_inflow_stats(data)
    if payroll_counts:
        best = max(
            payroll_counts.keys(),
            key=lambda a: (payroll_counts[a], payroll_sums[a]),
        )
        if best not in cc or payroll_counts[best] >= 2:
            return {best}

    inflow_counts: Counter[str] = Counter()
    inflow_sums: Counter[str] = Counter()
    for t in data.transaction_cache:
        if t.account_id and t.amount < 0 and t.account_id not in cc:
            inflow_counts[t.account_id] += 1
            inflow_sums[t.account_id] += abs(t.amount)
    if inflow_counts:
        best = max(
            inflow_counts.keys(),
            key=lambda a: (inflow_counts[a], inflow_sums[a]),
        )
        return {best}

    totals = Counter(
        t.account_id for t in data.transaction_cache if t.account_id
    )
    for aid, _ in totals.most_common():
        if aid not in cc:
            return {aid}
    return set()


def is_account_depository(
    data: AppData, account_id: str, by_id: dict[str, dict[str, Any]]
) -> bool:
    if is_linked_credit_card(data, account_id):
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
        if t.account_id and not is_linked_credit_card(data, t.account_id)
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