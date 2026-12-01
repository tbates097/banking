from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Literal

from app.models import AppData, TransactionSnapshot
from app.stream_review import normalize_merchant, parse_plaid_date
from app.account_reconcile import credit_card_account_aliases, credit_card_history_gap
from app.transaction_diagnostics import transaction_depth_diagnostics
from app.card_metrics_archive import metrics_transaction_feed
from app.transaction_discovery import (
    checking_transactions,
    credit_card_account_ids,
)

SpendSource = Literal["credit_card", "checking"]

CATEGORY_LABELS: dict[str, str] = {
    "food_and_drink": "Food & drink",
    "groceries": "Groceries",
    "travel": "Travel",
    "transportation": "Transportation",
    "shopping": "Shopping",
    "entertainment": "Entertainment",
    "personal_care": "Personal care",
    "medical": "Medical",
    "home": "Home",
    "bills_utilities": "Bills & utilities",
    "transfer_payment": "Transfer / payment",
    "other": "Other",
}

PFC_PRIMARY_MAP: dict[str, str] = {
    "FOOD_AND_DRINK": "food_and_drink",
    "GENERAL_MERCHANDISE": "shopping",
    "TRAVEL": "travel",
    "TRANSPORTATION": "transportation",
    "ENTERTAINMENT": "entertainment",
    "PERSONAL_CARE": "personal_care",
    "MEDICAL": "medical",
    "HOME_IMPROVEMENT": "home",
    "RENT_AND_UTILITIES": "bills_utilities",
    "UTILITIES": "bills_utilities",
    "LOAN_PAYMENTS": "transfer_payment",
    "BANK_FEES": "other",
    "GOVERNMENT_AND_NON_PROFIT": "other",
    "GENERAL_SERVICES": "other",
}

PFC_DETAILED_HINTS: list[tuple[str, str]] = [
    ("GROCERIES", "groceries"),
    ("SUPERMARKETS", "groceries"),
    ("GAS", "transportation"),
    ("RESTAURANTS", "food_and_drink"),
    ("FAST_FOOD", "food_and_drink"),
    ("CREDIT_CARD", "transfer_payment"),
    ("CREDIT_CARD_PAYMENT", "transfer_payment"),
]


def category_label(category_id: str) -> str:
    return CATEGORY_LABELS.get(category_id, category_id.replace("_", " ").title())


def _pfc_tokens(pfc_primary: str | None, pfc_detailed: str | None) -> str:
    parts: list[str] = []
    if pfc_detailed:
        parts.append(pfc_detailed.upper().replace(" ", "_"))
    if pfc_primary:
        parts.append(pfc_primary.upper().replace(" ", "_"))
    return " ".join(parts)


def suggest_spending_category(tx: TransactionSnapshot) -> tuple[str, str]:
    blob = _pfc_tokens(tx.pfc_primary, tx.pfc_detailed)
    for needle, cat_id in PFC_DETAILED_HINTS:
        if needle in blob:
            return cat_id, category_label(cat_id)
    primary = (tx.pfc_primary or "").upper().replace(" ", "_")
    if primary and primary in PFC_PRIMARY_MAP:
        cat_id = PFC_PRIMARY_MAP[primary]
        return cat_id, category_label(cat_id)
    if primary:
        for key, cat_id in PFC_PRIMARY_MAP.items():
            if key in primary or primary in key:
                return cat_id, category_label(cat_id)
    return "other", category_label("other")


def _card_labels(data: AppData) -> set[str]:
    labels: set[str] = set()
    for c in data.credit_cards:
        norm = normalize_merchant(c.name)
        if norm:
            labels.add(norm)
        if c.mask:
            labels.add(c.mask)
    return labels


def is_cc_payment_on_checking(tx: TransactionSnapshot, data: AppData) -> bool:
    if tx.amount <= 0:
        return False
    blob = _pfc_tokens(tx.pfc_primary, tx.pfc_detailed)
    if "LOAN_PAYMENTS" in blob or "CREDIT_CARD" in blob:
        return True
    label = (tx.merchant_name or tx.name or "").lower()
    for card in data.credit_cards:
        name_l = (card.name or "").lower()
        if name_l and name_l in label:
            return True
        if card.mask and card.mask in label:
            return True
    norm = normalize_merchant(tx.merchant_name or tx.name)
    for hint in _card_labels(data):
        if hint and len(hint) >= 4 and (hint in norm or norm.startswith(hint)):
            return True
    if re.search(r"\b(card|payment|autopay|pymt)\b", label):
        if any(w in label for w in ("capital", "venture", "citi", "chase", "amex", "discover")):
            return True
    return False


def _tx_norm(tx: TransactionSnapshot) -> str:
    return normalize_merchant(tx.merchant_name or tx.name or "unknown")


def resolve_spending_category(
    data: AppData, tx: TransactionSnapshot
) -> tuple[str, str, bool]:
    norm = _tx_norm(tx)
    stored = data.merchant_spending_categories.get(norm) if norm else None
    if stored:
        return stored, category_label(stored), False
    cat_id, label = suggest_spending_category(tx)
    return cat_id, label, True


def _canonical_card_id(data: AppData, account_id: str | None) -> str | None:
    if not account_id:
        return None
    return credit_card_account_aliases(data).get(account_id)


def _is_card_account_payment(tx: TransactionSnapshot) -> bool:
    if tx.amount >= 0:
        return False
    blob = _pfc_tokens(tx.pfc_primary, tx.pfc_detailed)
    if "LOAN_PAYMENTS" in blob or "CREDIT_CARD" in blob:
        return True
    label = (tx.merchant_name or tx.name or "").lower()
    return any(w in label for w in ("payment", "autopay", "pymt", "thank you"))


def _card_purchase_amount(tx: TransactionSnapshot) -> float | None:
    if tx.pending:
        return None
    if tx.amount > 0:
        return float(tx.amount)
    if tx.amount < 0 and not _is_card_account_payment(tx):
        return abs(float(tx.amount))
    return None


def _eligible_card_spend(
    tx: TransactionSnapshot, data: AppData
) -> tuple[str, float] | None:
    """Return (canonical planner card id, purchase amount) when tx is a card purchase."""
    cid = _canonical_card_id(data, tx.account_id)
    if not cid:
        return None
    amt = _card_purchase_amount(tx)
    if amt is None:
        return None
    return cid, amt


def _eligible_checking_spend(tx: TransactionSnapshot, data: AppData) -> bool:
    if tx.pending:
        return False
    if tx.amount <= 0:
        return False
    norm = _tx_norm(tx)
    role = data.merchant_roles.get(norm) if norm else None
    if role == "bill":
        return False
    if is_cc_payment_on_checking(tx, data):
        return False
    return True


def _month_key(ds: str) -> str | None:
    pd = parse_plaid_date(ds)
    if not pd:
        return None
    return pd.strftime("%Y-%m")


def card_account_labels(data: AppData) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in data.credit_cards:
        label = c.name + (f" ···{c.mask}" if c.mask else "")
        out[c.account_id] = label
    return out


def enriched_spending_rows(data: AppData) -> list[dict[str, Any]]:
    checking_ids = {t.account_id for t in checking_transactions(data) if t.account_id}
    labels = card_account_labels(data)
    rows: list[dict[str, Any]] = []
    for tx in metrics_transaction_feed(data):
        source: SpendSource | None = None
        card_hit = _eligible_card_spend(tx, data)
        purchase_amt = None
        if card_hit:
            source = "credit_card"
            card_id, purchase_amt = card_hit
        elif tx.account_id in checking_ids and _eligible_checking_spend(tx, data):
            source = "checking"
            card_id = None
        else:
            card_id = None
        if not source:
            continue
        cat_id, cat_label, needs_review = resolve_spending_category(data, tx)
        norm = _tx_norm(tx)
        acct_id = card_id if source == "credit_card" else tx.account_id
        acct_label = labels.get(acct_id or "", "Checking")
        if source == "checking":
            acct_label = "Checking"
        row_amt = purchase_amt if purchase_amt is not None else tx.amount
        rows.append(
            {
                "transaction_id": tx.transaction_id,
                "date": tx.date,
                "month": _month_key(tx.date),
                "amount": round(float(row_amt), 2),
                "merchant_name": (tx.merchant_name or tx.name or "Unknown").strip(),
                "norm": norm,
                "account_id": acct_id,
                "account_label": acct_label,
                "source": source,
                "category_id": cat_id,
                "category_label": cat_label,
                "needs_category_review": needs_review,
                "pfc_primary": tx.pfc_primary,
                "pfc_detailed": tx.pfc_detailed,
            }
        )
    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows


def spending_table_items(
    data: AppData,
    month: str | None = None,
    account_id: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    cutoff = date.today() - timedelta(days=data.transactions_lookback_days)
    out: list[dict[str, Any]] = []
    for r in enriched_spending_rows(data):
        pd = parse_plaid_date(r["date"])
        if not pd or pd < cutoff:
            continue
        if month and r.get("month") != month:
            continue
        if account_id and r.get("account_id") != account_id:
            continue
        if account_id == "checking" and r.get("source") != "checking":
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out


def spending_metrics_payload(
    data: AppData,
    table_month: str | None = None,
    table_account_id: str | None = None,
    include_transactions: bool = True,
) -> dict[str, Any]:
    rows = enriched_spending_rows(data)
    cc_ids = credit_card_account_ids(data)
    labels = card_account_labels(data)
    cutoff = date.today() - timedelta(days=data.transactions_lookback_days)
    months_set: set[str] = set()
    by_month_card: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_month_aggregate: dict[str, float] = defaultdict(float)
    by_month_category: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_month_checking: dict[str, float] = defaultdict(float)

    for r in rows:
        mk = r.get("month")
        if not mk:
            continue
        pd = parse_plaid_date(r["date"])
        if not pd or pd < cutoff:
            continue
        months_set.add(mk)
        amt = float(r["amount"])
        by_month_aggregate[mk] += amt
        by_month_category[mk][r["category_id"]] += amt
        if r["source"] == "credit_card" and r["account_id"]:
            by_month_card[mk][r["account_id"]] += amt
        if r["source"] == "checking":
            by_month_checking[mk] += amt

    months_chrono = sorted(months_set)
    months_desc = sorted(months_set, reverse=True)
    current_month = date.today().strftime("%Y-%m")
    earliest_month = months_chrono[0] if months_chrono else None
    latest_month = months_chrono[-1] if months_chrono else None

    cards_meta = [
        {"account_id": c.account_id, "label": labels.get(c.account_id, c.name)}
        for c in sorted(data.credit_cards, key=lambda x: x.pay_priority)
    ]

    monthly: list[dict[str, Any]] = []
    for mk in months_desc:
        card_totals = {
            cid: round(by_month_card[mk].get(cid, 0), 2) for cid in cc_ids
        }
        categories = {
            cid: round(amt, 2)
            for cid, amt in sorted(
                by_month_category[mk].items(), key=lambda x: -x[1]
            )
        }
        monthly.append(
            {
                "month": mk,
                "aggregate": round(by_month_aggregate[mk], 2),
                "checking": round(by_month_checking[mk], 2),
                "by_card": card_totals,
                "by_category": [
                    {
                        "category_id": cid,
                        "label": category_label(cid),
                        "amount": amt,
                    }
                    for cid, amt in categories.items()
                ],
            }
        )

    cur_agg = round(by_month_aggregate.get(current_month, 0), 2)
    cur_by_card = {
        cid: round(by_month_card.get(current_month, {}).get(cid, 0), 2)
        for cid in cc_ids
    }

    def series_amount(mk: str) -> float:
        if not table_account_id:
            return by_month_aggregate[mk]
        if table_account_id == "checking":
            return by_month_checking[mk]
        return by_month_card[mk].get(table_account_id, 0.0)

    through = table_month or latest_month or current_month

    def month_has_chart_spend(mk: str) -> bool:
        return series_amount(mk) > 0

    series_months = [
        m
        for m in months_chrono
        if m <= through and month_has_chart_spend(m)
    ]
    spend_series = [
        {"month": mk, "amount": round(series_amount(mk), 2)} for mk in series_months
    ]
    months_visible = [row for row in monthly if month_has_chart_spend(row["month"])]

    tx_month = table_month or current_month
    cat_focus: dict[str, float] = defaultdict(float)
    for r in rows:
        if r.get("month") != tx_month:
            continue
        pd = parse_plaid_date(r["date"])
        if not pd or pd < cutoff:
            continue
        if table_account_id == "checking":
            if r.get("source") != "checking":
                continue
        elif table_account_id:
            if r.get("account_id") != table_account_id:
                continue
        cat_focus[r["category_id"]] += float(r["amount"])

    payload: dict[str, Any] = {
        "current_month": current_month,
        "current_month_aggregate": cur_agg,
        "current_month_by_card": cur_by_card,
        "cards": cards_meta,
        "months": months_visible,
        "months_all": monthly,
        "card_metrics_archive_size": len(data.card_metrics_archive),
        "category_options": [
            {"id": k, "label": v} for k, v in CATEGORY_LABELS.items()
        ],
        "transaction_count": len(rows),
        "lookback_days": data.transactions_lookback_days,
        "earliest_month": earliest_month,
        "latest_month": latest_month,
        "chart_through_month": through,
        "chart_account_id": table_account_id or "",
        "spend_series": spend_series,
        "focus_month": tx_month,
        "focus_month_aggregate": round(
            series_amount(tx_month) if tx_month in by_month_aggregate else 0, 2
        ),
        "focus_month_categories": [
            {
                "category_id": cid,
                "label": category_label(cid),
                "amount": round(amt, 2),
            }
            for cid, amt in sorted(cat_focus.items(), key=lambda x: -x[1])
        ],
        "card_history": credit_card_history_gap(data),
        "transaction_depth": transaction_depth_diagnostics(data),
    }
    if include_transactions:
        payload["transactions"] = spending_table_items(
            data,
            month=tx_month,
            account_id=table_account_id,
        )
    return payload


def spending_review_items(data: AppData) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    cutoff = date.today() - timedelta(days=data.transactions_lookback_days)
    for r in enriched_spending_rows(data):
        if not r["needs_category_review"]:
            continue
        norm = r["norm"]
        if not norm or norm in data.merchant_spending_categories:
            continue
        pd = parse_plaid_date(r["date"])
        if not pd or pd < cutoff:
            continue
        g = groups.get(norm)
        if not g:
            g = {
                "norm": norm,
                "display_name": r["merchant_name"],
                "suggested_category_id": r["category_id"],
                "suggested_category_label": r["category_label"],
                "transaction_count": 0,
                "total_amount": 0.0,
                "recent_dates": [],
                "sample_account_label": r["account_label"],
            }
            groups[norm] = g
        g["transaction_count"] += 1
        g["total_amount"] += r["amount"]
        if len(g["recent_dates"]) < 5:
            g["recent_dates"].append(r["date"])
    out = list(groups.values())
    for g in out:
        g["total_amount"] = round(g["total_amount"], 2)
    out.sort(key=lambda x: (-x["total_amount"], x["display_name"]))
    return out


def spending_review_count(data: AppData) -> int:
    return len(spending_review_items(data))


def apply_spending_merchant_patch(
    data: AppData, norm: str, category_id: str
) -> AppData:
    if category_id not in CATEGORY_LABELS:
        raise ValueError(f"Unknown category: {category_id}")
    data.merchant_spending_categories[norm] = category_id
    return data