from __future__ import annotations

import logging
from typing import Any

from plaid import ApiClient, Configuration, Environment
from plaid.api import plaid_api
from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest
from plaid.model.accounts_get_request import AccountsGetRequest
from plaid.model.country_code import CountryCode
from plaid.model.item_public_token_exchange_request import (
    ItemPublicTokenExchangeRequest,
)
from plaid.model.link_token_create_request import LinkTokenCreateRequest
from plaid.model.link_token_create_request_update import LinkTokenCreateRequestUpdate
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.link_token_transactions import LinkTokenTransactions
from plaid.model.products import Products
from plaid.model.transactions_recurring_get_request import (
    TransactionsRecurringGetRequest,
)
from plaid.model.transactions_refresh_request import TransactionsRefreshRequest

from dataclasses import dataclass, field

from app.account_reconcile import reconcile_accounts_from_transactions
from app.plaid_accounts import (
    has_depository_linked,
    refresh_plaid_linked_accounts,
    validate_bill_account_alignment,
)
from app.config import get_settings
from app.credit_cards import merge_credit_cards_from_plaid
from app.income_infer import infer_income
from app.models import AppData
from app.stream_review import (
    merge_plaid_streams,
    reopen_auto_classifications,
    suppress_non_checking_stream_reviews,
)
from app.plaid_items import (
    append_plaid_item,
    bank_linked,
    ensure_plaid_items,
    replace_plaid_items,
    sync_legacy_fields,
)
from app.store import decrypt_token, encrypt_token
from app.transaction_discovery import (
    apply_merchant_roles,
    discover_stream_candidates,
    sync_transactions,
)

log = logging.getLogger(__name__)


@dataclass
class SyncResult:
    data: AppData
    warnings: list[str] = field(default_factory=list)
    credit_cards_from_plaid: int = 0


def _env() -> Environment:
    e = get_settings().plaid_env.lower()
    if e == "production":
        return Environment.Production
    if e == "development":
        return Environment.Development
    return Environment.Sandbox


def plaid_client() -> plaid_api.PlaidApi:
    cfg = Configuration(
        host=_env(),
        api_key={
            "clientId": get_settings().plaid_client_id,
            "secret": get_settings().plaid_secret,
        },
    )
    return plaid_api.PlaidApi(ApiClient(cfg))


def create_link_token(
    user_id: str = "default-user",
    access_token: str | None = None,
    link_mode: str = "update_accounts",
) -> str:
    """link_mode: update_accounts (same Item, account select) or new_institution (picker)."""
    client = plaid_client()
    req_kwargs: dict[str, Any] = {
        "products": [Products("transactions")],
        "client_name": "Cash Flow Planner",
        "country_codes": [CountryCode("US")],
        "language": "en",
        "user": LinkTokenCreateRequestUser(client_user_id=user_id),
        "transactions": LinkTokenTransactions(days_requested=730),
    }
    use_update = bool(access_token) and link_mode == "update_accounts"
    if use_update:
        req_kwargs["access_token"] = access_token
        req_kwargs["update"] = LinkTokenCreateRequestUpdate(
            account_selection_enabled=True,
        )
        # No account_filters here — filters hide credit accounts and can cause
        # update mode to drop previously linked cards when adding checking.
    req = LinkTokenCreateRequest(**req_kwargs)
    resp = client.link_token_create(req)
    return resp["link_token"]


def exchange_public_token(public_token: str) -> tuple[str, str]:
    client = plaid_client()
    resp = client.item_public_token_exchange(
        ItemPublicTokenExchangeRequest(public_token=public_token)
    )
    return resp["access_token"], resp["item_id"]


def _account_dicts(resp: Any) -> list[dict[str, Any]]:
    return [a.to_dict() if hasattr(a, "to_dict") else dict(a) for a in resp["accounts"]]


_SAVINGS_SUBTYPES = frozenset(
    {"savings", "money market", "cd", "hsa", "certificate of deposit"}
)


def _pick_checking_account(
    accounts: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[str]]:
    """Pick primary checking and all depository accounts used for transaction import."""
    depository = [a for a in accounts if (a.get("type") or "").lower() == "depository"]
    import_ids = [
        a["account_id"]
        for a in depository
        if (a.get("subtype") or "").lower() not in _SAVINGS_SUBTYPES
    ]
    checking = None
    for a in depository:
        if (a.get("subtype") or "").lower() == "checking":
            checking = a
            break
    if not checking and depository:
        for a in depository:
            if (a.get("subtype") or "").lower() not in _SAVINGS_SUBTYPES:
                checking = a
                break
    if not checking and import_ids:
        checking = next(
            (a for a in depository if a["account_id"] == import_ids[0]),
            depository[0],
        )
    return checking, import_ids


def _fetch_balance_accounts(
    client: plaid_api.PlaidApi, access: str, warnings: list[str]
) -> list[dict[str, Any]]:
    balance_accounts: list[dict[str, Any]] = []
    try:
        bal_resp = client.accounts_balance_get(
            AccountsBalanceGetRequest(access_token=access)
        )
        balance_accounts = _account_dicts(bal_resp)
    except Exception:
        log.exception("accounts_balance_get failed")
        warnings.append(
            "Could not refresh balances from bank; using last known values where possible."
        )
    if not balance_accounts:
        acct_resp = client.accounts_get(AccountsGetRequest(access_token=access))
        balance_accounts = _account_dicts(acct_resp)
    return balance_accounts


def _request_transactions_refresh(
    client: plaid_api.PlaidApi, access: str, warnings: list[str]
) -> None:
    try:
        client.transactions_refresh(TransactionsRefreshRequest(access_token=access))
        warnings.append(
            "Asked your bank (via Plaid) to refresh transaction history — "
            "sync may take longer this time."
        )
    except Exception:
        log.exception("transactions_refresh failed")
        warnings.append(
            "Could not request a Plaid transaction refresh; continuing with sync."
        )


def sync_from_plaid(data: AppData) -> SyncResult:
    ensure_plaid_items(data)
    manual_bills_snapshot = [b.model_copy(deep=True) for b in data.manual_bills]
    if not bank_linked(data):
        raise ValueError("Bank not connected")
    client = plaid_client()
    warnings: list[str] = []
    all_by_id: dict[str, dict[str, Any]] = {}
    account_item_map: dict[str, str] = {}
    cc_total = 0
    data.last_sync_transaction_stats = {}

    refresh_done = False
    for item in data.plaid_items:
        access = decrypt_token(item.access_token_enc)
        if not access:
            raise ValueError(
                "Bank token could not be decrypted. Reconnect the bank "
                "(TOKEN_FERNET_KEY must match the key used when you first linked)."
            )
        if not refresh_done:
            _request_transactions_refresh(client, access, warnings)
            refresh_done = True
        balance_accounts = _fetch_balance_accounts(client, access, warnings)
        for acct in balance_accounts:
            aid = acct.get("account_id")
            if not aid:
                continue
            all_by_id[aid] = acct
            account_item_map[aid] = item.item_id

        data, tx_warn = sync_transactions(client, access, data, item)
        warnings.extend(tx_warn)

        rec_kw: dict[str, Any] = {"access_token": access}
        item_checking, _ = _pick_checking_account(balance_accounts)
        if item_checking:
            rec_kw["account_ids"] = [item_checking["account_id"]]
        elif data.checking_account_id and data.checking_account_id in all_by_id:
            rec_kw["account_ids"] = [data.checking_account_id]
        req = TransactionsRecurringGetRequest(**rec_kw)
        try:
            rec = client.transactions_recurring_get(req)

            def _d(s: Any) -> dict[str, Any]:
                return s.to_dict() if hasattr(s, "to_dict") else dict(s)

            inflows = [_d(s) for s in rec["inflow_streams"]]
            outflows = [_d(s) for s in rec["outflow_streams"]]
            data = merge_plaid_streams(data, inflows, outflows)
        except Exception:
            log.exception("transactions_recurring_get failed for item %s", item.item_id)

    balance_accounts = list(all_by_id.values())

    from app.account_reconcile import refresh_plaid_account_types

    refresh_plaid_account_types(data, balance_accounts)

    checking, import_ids = _pick_checking_account(balance_accounts)
    data.transaction_import_account_ids = import_ids
    if checking:
        data.checking_account_id = checking["account_id"]
        data.checking_account_name = (
            checking.get("official_name") or checking.get("name") or "Checking"
        )
        data.checking_account_mask = checking.get("mask")
        cur = (checking.get("balances") or {}).get("current")
        if cur is not None:
            data.balance = float(cur)
    else:
        warnings.append(
            "No depository account found for transactions; credit cards only may be visible."
        )

    cc_count, cc_warn = merge_credit_cards_from_plaid(data, balance_accounts)
    warnings.extend(cc_warn)
    cc_total = cc_count

    data, rec_warn = reconcile_accounts_from_transactions(data, balance_accounts)
    warnings.extend(rec_warn)
    refresh_plaid_linked_accounts(
        data,
        balance_accounts,
        account_item_map=account_item_map,
    )
    warnings.extend(validate_bill_account_alignment(data))
    if data.plaid_linked_accounts and not has_depository_linked(data):
        warnings.append(
            "No checking account linked — only credit cards are visible. "
            "Add checking on an existing bank or connect another institution."
        )
    sync_legacy_fields(data)

    if len(data.plaid_items) > 1:
        warnings.append(
            f"Syncing {len(data.plaid_items)} bank connections — "
            "checking for bills, cards from any linked institution."
        )
    if data.bill_setup_complete:
        data = discover_stream_candidates(data)
    data = apply_merchant_roles(data)
    reopen_auto_classifications(data)
    data = infer_income(data)
    suppress_non_checking_stream_reviews(data)
    from app.bill_schedule import refresh_bill_days_from_transactions

    data, bill_hints = refresh_bill_days_from_transactions(data)
    warnings.extend(bill_hints)
    from app.card_metrics_archive import merge_card_metrics_archive
    from app.transaction_diagnostics import sync_depth_summary_line

    data = merge_card_metrics_archive(data)
    n_arch = len(data.card_metrics_archive)
    if n_arch:
        warnings.append(
            f"Card metrics archive: {n_arch} transactions (grows each Sync while Plaid "
            "only sends ~90 days on credit cards — history builds over time)."
        )
    warnings.append(sync_depth_summary_line(data))
    data.manual_bills = manual_bills_snapshot
    return SyncResult(
        data=data, warnings=warnings, credit_cards_from_plaid=cc_total
    )


def serialize_plaid(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return obj


def store_token(
    data: AppData,
    access_token: str,
    item_id: str,
    *,
    institution_name: str = "",
    replace: bool = True,
) -> AppData:
    if replace or not data.plaid_items:
        data = replace_plaid_items(
            data, access_token, item_id, institution_name=institution_name
        )
    else:
        data = append_plaid_item(
            data, access_token, item_id, institution_name=institution_name
        )
    return data