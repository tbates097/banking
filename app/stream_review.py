from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.models import AppData, StreamOverride, StreamRecord

SUGGEST_BILL_PRIMARY = {
    "RENT_AND_UTILITIES",
    "LOAN_PAYMENTS",
    "BILLS_AND_UTILITIES",
}
SUGGEST_INCOME_PRIMARY = {"INCOME"}
DISMISS_PFC = {"FOOD_AND_DRINK", "GAS"}


def normalize_merchant(name: str | None) -> str:
    if not name:
        return ""
    s = name.lower().strip()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def parse_plaid_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    return None


def pfc_primary(category: str | None) -> str:
    if not category:
        return ""
    return category.split("/")[0].upper().replace(" ", "_")


def suggest_role(
    direction: str,
    category: str | None,
    merchant: str | None,
    blocklist: list[str],
) -> str | None:
    norm = normalize_merchant(merchant)
    if norm and any(norm == b or norm.startswith(b) for b in blocklist):
        return "not_recurring"
    primary = pfc_primary(category)
    if direction == "outflow":
        if any(p in primary for p in SUGGEST_BILL_PRIMARY):
            return "bill"
        if any(p in primary for p in DISMISS_PFC):
            return "not_recurring"
    if direction == "inflow" and "INCOME" in primary:
        return "income"
    return None


def plaid_stream_to_record(raw: dict[str, Any], direction: str) -> StreamRecord:
    def amt(obj: object) -> float:
        if obj is None:
            return 0.0
        if isinstance(obj, (int, float)):
            return float(obj)
        if isinstance(obj, dict):
            return float(obj.get("amount", 0) or 0)
        return 0.0

    freq = (raw.get("frequency") or "unknown").lower()
    mapping = {
        "weekly": "weekly",
        "biweekly": "biweekly",
        "semi_monthly": "semi_monthly",
        "monthly": "monthly",
        "annually": "annually",
    }
    cadence = mapping.get(freq, "unknown")
    pfc = raw.get("personal_finance_category") or {}
    cat = pfc.get("detailed") or (
        "/".join(raw.get("category") or []) if raw.get("category") else None
    )
    nd = raw.get("predicted_next_date") or raw.get("last_date")
    next_d = parse_plaid_date(nd)
    last_date = parse_plaid_date(raw.get("last_date"))
    return StreamRecord(
        stream_id=raw["stream_id"],
        account_id=raw.get("account_id"),
        direction=direction,  # type: ignore[arg-type]
        description=raw.get("description") or "",
        merchant_name=raw.get("merchant_name"),
        amount=abs(amt(raw.get("last_amount")) or amt(raw.get("average_amount"))),
        average_amount=abs(amt(raw.get("average_amount"))),
        frequency=cadence,  # type: ignore[arg-type]
        next_date=next_d,
        last_date=last_date,
        category=cat,
        plaid_status=raw.get("status"),
        is_active=bool(raw.get("is_active", True)),
        role="unclassified",
        review_status="pending",
        needs_review=True,
    )


def merge_stream(
    existing: StreamRecord | None,
    incoming: StreamRecord,
    blocklist: list[str],
    *,
    heuristics_enabled: bool = True,
) -> StreamRecord:
    if existing:
        inc = incoming
        merged = existing.model_copy(deep=True)
        merged.description = inc.description or merged.description
        merged.merchant_name = inc.merchant_name or merged.merchant_name
        merged.category = inc.category or merged.category
        merged.plaid_status = inc.plaid_status
        merged.is_active = inc.is_active
        merged.average_amount = inc.average_amount
        if merged.override.amount is None:
            new_amt = inc.amount
        else:
            new_amt = merged.override.amount
        bank_amt = inc.amount
        merged.amount = bank_amt
        if merged.override.next_date is None:
            merged.next_date = inc.next_date
        else:
            merged.next_date = merged.override.next_date
        if merged.override.cadence is None:
            merged.frequency = inc.frequency
        bill_table_locked = merged.override.schedule_locked or merged.override.amount is not None
        if (
            not merged.user_confirmed
            and not bill_table_locked
            and merged.review_status == "confirmed"
        ):
            if merged.role in ("bill", "income", "not_recurring"):
                merged.suggested_role = merged.suggested_role or merged.role  # type: ignore[assignment]
                merged.role = "unclassified"
                merged.review_status = "auto_suggested"
                merged.needs_review = True
        if (
            merged.user_confirmed
            and merged.review_status == "confirmed"
            and merged.role in ("bill", "income")
            and abs(bank_amt - (existing.amount or 0)) > 0.01
            and not merged.override.acknowledged_update
        ):
            merged.updated_from_bank = True
            merged.needs_review = True
        elif merged.user_confirmed and merged.review_status == "confirmed":
            merged.needs_review = False
        if merged.user_confirmed and merged.role in ("not_recurring", "ignored"):
            merged.needs_review = False
        return merged

    rec = incoming
    status = (rec.plaid_status or "").upper()
    if not rec.is_active or status == "TOMBSTONED":
        rec.role = "ignored"
        rec.review_status = "confirmed"
        rec.needs_review = False
        return rec

    if not heuristics_enabled:
        rec.role = "unclassified"
        rec.review_status = "pending"
        rec.needs_review = True
        rec.suggested_role = None
        return rec

    suggestion = suggest_role(
        rec.direction, rec.category, rec.merchant_name, blocklist
    )
    if suggestion:
        rec.suggested_role = suggestion  # type: ignore[assignment]
        rec.review_status = "auto_suggested"
    else:
        rec.review_status = "pending"
    rec.role = "unclassified"
    rec.needs_review = True
    return rec


def account_display_label(data: AppData, account_id: str | None) -> str:
    if account_id and account_id == data.checking_account_id:
        name = data.checking_account_name or "Checking"
        if data.checking_account_mask:
            return f"{name} ···{data.checking_account_mask}"
        return name
    if not account_id and data.checking_account_id:
        name = data.checking_account_name or "Checking"
        if data.checking_account_mask:
            return f"{name} ···{data.checking_account_mask}"
        return name
    if account_id:
        for c in data.credit_cards:
            if c.account_id == account_id:
                mask = f" ···{c.mask}" if c.mask else ""
                return f"{c.name}{mask}"
        tail = account_id[-4:] if len(account_id) >= 4 else account_id
        return f"Account ···{tail}"
    return "Bank account"


def credit_card_account_ids(data: AppData) -> set[str]:
    return {c.account_id for c in data.credit_cards if c.account_id}


def stream_belongs_to_checking(data: AppData, s: StreamRecord) -> bool:
    cid = data.checking_account_id
    if not cid:
        return True
    if s.stream_id.startswith("discovered:"):
        return True
    if s.account_id:
        return s.account_id == cid
    if (s.plaid_status or "").upper() == "DISCOVERED":
        return True
    return False


def reopen_auto_classifications(data: AppData) -> None:
    """Undo confirmed roles that were never explicitly confirmed by the user."""
    for s in data.streams.values():
        if s.user_confirmed or s.role == "ignored":
            continue
        if s.override.schedule_locked or s.override.amount is not None:
            continue
        if s.review_status != "confirmed":
            continue
        if s.role not in ("bill", "income", "not_recurring"):
            continue
        s.suggested_role = s.suggested_role or s.role  # type: ignore[assignment]
        s.role = "unclassified"
        s.review_status = "auto_suggested"
        s.needs_review = True


def suppress_non_checking_stream_reviews(data: AppData) -> None:
    cc = credit_card_account_ids(data)
    cid = data.checking_account_id
    for s in data.streams.values():
        if s.account_id and s.account_id in cc:
            s.needs_review = False
            if s.role == "unclassified":
                s.role = "ignored"
        elif cid and s.account_id and s.account_id != cid:
            s.needs_review = False
            if s.role == "unclassified":
                s.role = "ignored"


def _recurring_stream_for_checking(
    data: AppData, raw: dict[str, Any]
) -> bool:
    cid = data.checking_account_id
    if not cid:
        return True
    aid = raw.get("account_id")
    return aid == cid


def merge_plaid_streams(
    data: AppData,
    inflows: list[dict[str, Any]],
    outflows: list[dict[str, Any]],
    *,
    heuristics_enabled: bool | None = None,
) -> AppData:
    if heuristics_enabled is None:
        heuristics_enabled = data.bill_setup_complete
    seen: set[str] = set()
    for raw in outflows:
        if not _recurring_stream_for_checking(data, raw):
            continue
        sid = raw["stream_id"]
        seen.add(sid)
        inc = plaid_stream_to_record(raw, "outflow")
        data.streams[sid] = merge_stream(
            data.streams.get(sid),
            inc,
            data.merchant_blocklist,
            heuristics_enabled=heuristics_enabled,
        )
    for raw in inflows:
        if not _recurring_stream_for_checking(data, raw):
            continue
        sid = raw["stream_id"]
        seen.add(sid)
        inc = plaid_stream_to_record(raw, "inflow")
        data.streams[sid] = merge_stream(
            data.streams.get(sid),
            inc,
            data.merchant_blocklist,
            heuristics_enabled=heuristics_enabled,
        )
    for sid, rec in list(data.streams.items()):
        if sid not in seen and rec.plaid_status:
            if rec.role not in ("not_recurring", "ignored"):
                rec.is_active = False
    return data


def stream_needs_review_count(data: AppData) -> int:
    return sum(
        1
        for s in data.streams.values()
        if s.needs_review and stream_belongs_to_checking(data, s)
    )


def needs_review_count(data: AppData) -> int:
    from app.transaction_discovery import unreviewed_transactions_count

    return stream_needs_review_count(data) + unreviewed_transactions_count(data)


def apply_stream_patch(
    data: AppData,
    stream_id: str,
    body: dict[str, Any],
) -> StreamRecord:
    if stream_id not in data.streams:
        raise KeyError(stream_id)
    rec = data.streams[stream_id]
    role = body.get("role")
    if role:
        rec.role = role
        rec.review_status = "confirmed"
        rec.needs_review = False
        rec.user_confirmed = True
        rec.updated_from_bank = False
        rec.override.acknowledged_update = True
        norm = normalize_merchant(rec.merchant_name or rec.description)
        if norm and role in ("bill", "income", "not_recurring"):
            data.merchant_roles[norm] = role
    if "acknowledge_update" in body and body["acknowledge_update"]:
        rec.updated_from_bank = False
        rec.needs_review = False
        rec.override.acknowledged_update = True
    ov = body.get("override") or {}
    if ov:
        touched = False
        if "amount" in ov:
            rec.override.amount = ov["amount"]
            touched = True
        if "next_date" in ov and ov["next_date"]:
            rec.override.next_date = parse_plaid_date(ov["next_date"])
            touched = True
        if "cadence" in ov and ov["cadence"]:
            rec.override.cadence = ov["cadence"]
            touched = True
        if touched:
            rec.override.schedule_locked = True
            rec.user_confirmed = True
    if body.get("block_merchant"):
        norm = normalize_merchant(rec.merchant_name or rec.description)
        if norm and norm not in data.merchant_blocklist:
            data.merchant_blocklist.append(norm)
    if role == "not_recurring" and body.get("block_merchant"):
        rec.role = "not_recurring"
    data.streams[stream_id] = rec
    return rec