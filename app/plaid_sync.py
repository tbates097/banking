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
from plaid.model.products import Products
from plaid.model.transactions_recurring_get_request import (
    TransactionsRecurringGetRequest,
)

from app.config import get_settings
from app.models import AppData
from app.stream_review import merge_plaid_streams
from app.store import decrypt_token, encrypt_token

log = logging.getLogger(__name__)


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
    )
    resp = client.link_token_create(req)
    return resp["link_token"]


def exchange_public_token(public_token: str) -> tuple[str, str]:
    client = plaid_client()
    resp = client.item_public_token_exchange(
        ItemPublicTokenExchangeRequest(public_token=public_token)
    )
    return resp["access_token"], resp["item_id"]


def sync_from_plaid(data: AppData) -> AppData:
    token_cipher = data.plaid_access_token_enc
    if not token_cipher:
        raise ValueError("Bank not connected")
    access = decrypt_token(token_cipher)
    client = plaid_client()

    acct_resp = client.accounts_get(AccountsGetRequest(access_token=access))
    checking = None
    for a in acct_resp["accounts"]:
        if a["type"] == "depository" and a.get("subtype") == "checking":
            checking = a
            data.checking_account_id = a["account_id"]
            break
    if checking:
        bal = checking.get("balances") or {}
        cur = bal.get("current")
        if cur is not None:
            data.balance = float(cur)
        elif checking.get("account_id"):
            try:
                bal_resp = client.accounts_balance_get(
                    AccountsBalanceGetRequest(access_token=access)
                )
                for a in bal_resp["accounts"]:
                    if a["account_id"] == checking["account_id"]:
                        cur2 = a["balances"].get("current")
                        if cur2 is not None:
                            data.balance = float(cur2)
                        break
            except Exception:
                log.exception("balance refresh failed")

    account_ids = [data.checking_account_id] if data.checking_account_id else None
    req = TransactionsRecurringGetRequest(access_token=access)
    if account_ids:
        req = TransactionsRecurringGetRequest(
            access_token=access, account_ids=account_ids
        )
    rec = client.transactions_recurring_get(req)

    def _d(s: Any) -> dict[str, Any]:
        return s.to_dict() if hasattr(s, "to_dict") else dict(s)

    inflows = [_d(s) for s in rec["inflow_streams"]]
    outflows = [_d(s) for s in rec["outflow_streams"]]
    data = merge_plaid_streams(data, inflows, outflows)
    _apply_income_from_streams(data)
    return data


def _apply_income_from_streams(data: AppData) -> None:
    for s in data.streams.values():
        if s.review_status != "confirmed" or s.role != "income":
            continue
        amt = s.override.amount if s.override.amount is not None else s.amount
        if s.frequency == "monthly" and s.next_date:
            data.income.rental_amount = amt
            data.income.rental_day = s.next_date.day
        elif s.frequency == "biweekly" and s.next_date:
            data.income.paycheck_amount = amt
            data.income.paycheck_next = s.next_date.isoformat()


def serialize_plaid(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return obj


def store_token(data: AppData, access_token: str, item_id: str) -> AppData:
    data.plaid_access_token_enc = encrypt_token(access_token)
    data.plaid_item_id = item_id
    return data