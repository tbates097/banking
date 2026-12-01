from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from plaid.api import plaid_api
from plaid.model.transactions_get_request import TransactionsGetRequest
from plaid.model.transactions_get_request_options import TransactionsGetRequestOptions

from app.account_reconcile import credit_card_account_aliases
from app.models import AppData
from app.plaid_items import ensure_plaid_items
from app.store import decrypt_token
from app.stream_review import parse_plaid_date

log = logging.getLogger(__name__)


def _access_for_account(data: AppData, account_id: str) -> str | None:
    ensure_plaid_items(data)
    item_id: str | None = None
    for la in data.plaid_linked_accounts:
        if la.account_id == account_id and la.plaid_item_id:
            item_id = la.plaid_item_id
            break
    for card in data.credit_cards:
        if card.account_id == account_id:
            for la in data.plaid_linked_accounts:
                if la.account_id == account_id and la.plaid_item_id:
                    item_id = la.plaid_item_id
                    break
    if not item_id and len(data.plaid_items) == 1:
        item_id = data.plaid_items[0].item_id
    if not item_id:
        return None
    for item in data.plaid_items:
        if item.item_id == item_id:
            return decrypt_token(item.access_token_enc) or None
    return None


def transactions_get_for_account(
    client: plaid_api.PlaidApi,
    access_token: str,
    account_id: str,
    start: date,
    end: date,
    *,
    page_size: int = 500,
) -> tuple[list[dict[str, Any]], int]:
    """Fetch all transactions/get rows for one account and date window."""
    offset = 0
    total_reported: int | None = None
    rows: list[dict[str, Any]] = []
    while True:
        options = TransactionsGetRequestOptions(
            account_ids=[account_id],
            offset=offset,
            count=min(page_size, 500),
        )
        req = TransactionsGetRequest(
            access_token=access_token,
            start_date=start,
            end_date=end,
            options=options,
        )
        resp = client.transactions_get(req)
        resp_d = resp.to_dict() if hasattr(resp, "to_dict") else dict(resp)
        if total_reported is None:
            total_reported = int(resp_d.get("total_transactions") or 0)
        batch = resp_d.get("transactions") or []
        for raw in batch:
            rows.append(raw.to_dict() if hasattr(raw, "to_dict") else dict(raw))
        offset += len(batch)
        if offset >= (total_reported or 0) or not batch:
            break
        if offset > 20_000:
            log.warning("transactions/get pagination cap hit for %s", account_id)
            break
    return rows, total_reported or len(rows)


def probe_credit_card_get_vs_cache(data: AppData, client: plaid_api.PlaidApi) -> dict[str, Any]:
    """Compare transactions/sync cache depth vs transactions/get per credit card."""
    end = date.today()
    start = end - timedelta(days=data.transactions_lookback_days)
    aliases = credit_card_account_aliases(data)
    cards_out: list[dict[str, Any]] = []
    for card in data.credit_cards:
        if not card.account_id:
            continue
        aid_ids = sorted({aid for aid, c in aliases.items() if c == card.account_id})
        access = _access_for_account(data, card.account_id)
        if not access:
            cards_out.append(
                {
                    "card_account_id": card.account_id,
                    "label": card.name,
                    "mask": card.mask,
                    "error": "no_access_token_for_account",
                }
            )
            continue

        cache_by_id: dict[str, int] = {}
        cache_dates: list[date] = []
        for aid in aid_ids:
            n = 0
            for t in data.transaction_cache:
                if t.account_id == aid:
                    n += 1
                    pd = parse_plaid_date(t.date)
                    if pd:
                        cache_dates.append(pd)
            cache_by_id[aid] = n

        get_by_id: dict[str, Any] = {}
        for aid in aid_ids:
            try:
                rows, total = transactions_get_for_account(
                    client, access, aid, start, end
                )
                dates = []
                for r in rows:
                    ds = r.get("date") or r.get("authorized_date")
                    if isinstance(ds, str):
                        pd = parse_plaid_date(ds)
                        if pd:
                            dates.append(pd)
                get_by_id[aid] = {
                    "total_transactions": total,
                    "fetched": len(rows),
                    "date_min": min(dates).isoformat() if dates else None,
                    "date_max": max(dates).isoformat() if dates else None,
                    "span_days": (
                        (max(dates) - min(dates)).days if len(dates) >= 2 else 0
                    ),
                }
            except Exception as e:
                log.exception("transactions/get failed for %s", aid)
                get_by_id[aid] = {"error": str(e)}

        current_get = get_by_id.get(card.account_id, {})
        cards_out.append(
            {
                "card_account_id": card.account_id,
                "label": card.name,
                "mask": card.mask,
                "linked_account_ids": aid_ids,
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
                "cache_tx_count_by_account_id": cache_by_id,
                "cache_tx_total": sum(cache_by_id.values()),
                "cache_span_days": (
                    (max(cache_dates) - min(cache_dates)).days
                    if len(cache_dates) >= 2
                    else 0
                ),
                "transactions_get": get_by_id,
                "get_deepens_vs_cache": any(
                    isinstance(g, dict)
                    and g.get("fetched", 0) > cache_by_id.get(aid, 0)
                    for aid, g in get_by_id.items()
                ),
                "current_id_get_count": current_get.get("fetched")
                if isinstance(current_get, dict)
                else None,
            }
        )

    any_deeper = any(c.get("get_deepens_vs_cache") for c in cards_out)
    return {
        "lookback_days": data.transactions_lookback_days,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "cards": cards_out,
        "transactions_get_can_help": any_deeper,
        "note": (
            "If transactions_get_can_help is false, /transactions/get returns no more "
            "history than Sync for the same account ids — the limit is on Plaid/Capital One."
        ),
    }