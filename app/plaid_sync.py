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
from plaid.model.link_token_create_request_user import LinkTokenCreateRequestUser
from plaid.model.link_token_transactions import LinkTokenTransactions
from plaid.model.products import Products
from plaid.model.transactions_recurring_get_request import (
    TransactionsRecurringGetRequest,
)

from dataclasses import dataclass, field

from app.config import get_settings
from app.credit_cards import merge_credit_cards_from_plaid
from app.income_infer import infer_income
from app.models import AppData
from app.stream_review import (
    merge_plaid_streams,
    reopen_auto_classifications,
    suppress_non_checking_stream_reviews,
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


def create_link_token(user_id: str = "default-user") -> str:
    client = plaid_client()
    req = LinkTokenCreateRequest(
        products=[Products("transactions")],
        client_name="Cash Flow Planner",
        country_codes=[CountryCode("US")],
        language="en",
        user=LinkTokenCreateRequestUser(client_user_id=user_id),
        transactions=LinkTokenTransactions(days_requested=730),
    )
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


def sync_from_plaid(data: AppData) -> SyncResult:
    token_cipher = data.plaid_access_token_enc
    if not token_cipher:
        raise ValueError("Bank not connected")
    access = decrypt_token(token_cipher)
    client = plaid_client()
    warnings: list[str] = []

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

    checking = None
    for a in balance_accounts:
        if a.get("type") == "depository" and a.get("subtype") == "checking":
            checking = a
            data.checking_account_id = a["account_id"]
            data.checking_account_name = (
                a.get("official_name") or a.get("name") or "Checking"
            )
            data.checking_account_mask = a.get("mask")
            cur = (a.get("balances") or {}).get("current")
            if cur is not None:
                data.balance = float(cur)
            break

    cc_count, cc_warn = merge_credit_cards_from_plaid(data, balance_accounts)
    warnings.extend(cc_warn)

    data, tx_warn = sync_transactions(client, access, data)
    warnings.extend(tx_warn)

    rec_kw: dict[str, Any] = {"access_token": access}
    if data.checking_account_id:
        rec_kw["account_ids"] = [data.checking_account_id]
    req = TransactionsRecurringGetRequest(**rec_kw)
    rec = client.transactions_recurring_get(req)

    def _d(s: Any) -> dict[str, Any]:
        return s.to_dict() if hasattr(s, "to_dict") else dict(s)

    inflows = [_d(s) for s in rec["inflow_streams"]]
    outflows = [_d(s) for s in rec["outflow_streams"]]
    data = merge_plaid_streams(data, inflows, outflows)
    if data.bill_setup_complete:
        data = discover_stream_candidates(data)
    data = apply_merchant_roles(data)
    reopen_auto_classifications(data)
    data = infer_income(data)
    suppress_non_checking_stream_reviews(data)
    return SyncResult(
        data=data, warnings=warnings, credit_cards_from_plaid=cc_count
    )


def serialize_plaid(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return obj


def store_token(data: AppData, access_token: str, item_id: str) -> AppData:
    data.plaid_access_token_enc = encrypt_token(access_token)
    data.plaid_item_id = item_id
    return data