from __future__ import annotations

from typing import Any

from app.account_reconcile import is_linked_credit_card
from app.models import AppData
from app.plaid_accounts import has_depository_linked
from app.stream_review import stream_belongs_to_checking


def _reset_checking_streams(data: AppData) -> None:
    for s in data.streams.values():
        if not stream_belongs_to_checking(data, s):
            continue
        s.role = "unclassified"
        s.suggested_role = None
        s.review_status = "pending"
        s.needs_review = True
        s.user_confirmed = False
        s.updated_from_bank = False


def reopen_bill_labels(data: AppData) -> AppData:
    """Reopen payee labeling without clearing bank data or transaction cache."""
    data.bill_setup_complete = False
    data.merchant_roles.clear()
    _reset_checking_streams(data)
    return data


def reset_bill_setup(data: AppData) -> AppData:
    """Full reset: labels, transaction cache, sync cursor (bank link kept)."""
    data.bill_setup_complete = False
    data.merchant_roles.clear()
    data.plaid_transactions_cursor = None
    data.transaction_cache = []
    data.bill_label_account_ids = []
    linked = {a.account_id for a in data.plaid_linked_accounts}
    if data.checking_account_id and (
        data.checking_account_id not in linked
        or is_linked_credit_card(data, data.checking_account_id)
    ):
        data.checking_account_id = None
        data.checking_account_name = None
        data.checking_account_mask = None
    if data.transaction_import_account_ids:
        data.transaction_import_account_ids = [
            i
            for i in data.transaction_import_account_ids
            if i in linked and not is_linked_credit_card(data, i)
        ]
    _reset_checking_streams(data)
    return data


def complete_bill_setup(data: AppData) -> AppData:
    data.bill_setup_complete = True
    return data


def heuristics_enabled(data: AppData) -> bool:
    return bool(data.bill_setup_complete)


def onboarding_status(data: AppData) -> dict[str, Any]:
    bank_linked = bool(data.plaid_access_token_enc)
    depository = has_depository_linked(data) if data.plaid_linked_accounts else False
    accounts_ready = bool(data.bill_label_account_ids) and depository
    labeled_count = len(data.merchant_roles)
    setup_complete = data.bill_setup_complete

    steps = [
        {
            "id": "connect",
            "label": "Connect bank",
            "done": bank_linked,
        },
        {
            "id": "accounts",
            "label": "Choose accounts",
            "done": bank_linked and (accounts_ready or depository),
        },
        {
            "id": "label",
            "label": "Label payees",
            "done": setup_complete or labeled_count > 0,
        },
        {
            "id": "finish",
            "label": "Finish setup",
            "done": setup_complete,
        },
    ]
    current = "connect"
    if bank_linked:
        current = "accounts"
    if accounts_ready or (bank_linked and depository and labeled_count > 0):
        current = "label"
    if setup_complete:
        current = "finish"

    return {
        "steps": steps,
        "current_step": current,
        "show_welcome": not setup_complete and not bank_linked,
        "show_setup_overlay": bank_linked and not setup_complete,
        "bank_linked": bank_linked,
        "setup_complete": setup_complete,
        "labeled_payee_count": labeled_count,
    }