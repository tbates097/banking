from __future__ import annotations

from typing import Any

from app.account_reconcile import is_linked_credit_card
from app.models import AppData
from app.plaid_accounts import has_depository_linked
from app.plaid_items import bank_linked, clear_item_cursors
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


def refresh_onboarding_progress(data: AppData) -> None:
    p = data.onboarding_progress
    linked = bank_linked(data)
    depository = has_depository_linked(data) if data.plaid_linked_accounts else False
    accounts_ready = bool(data.bill_label_account_ids) and depository
    p.bank_linked = linked
    if accounts_ready:
        p.accounts_configured = True
    if data.merchant_roles:
        p.bills_labeled = True
    if data.bill_setup_complete:
        p.setup_complete = True


def dismiss_welcome(data: AppData) -> AppData:
    data.onboarding_progress.welcome_dismissed = True
    return data


def mark_accounts_configured(data: AppData) -> AppData:
    data.onboarding_progress.accounts_configured = True
    return data


def reopen_bill_labels(data: AppData) -> AppData:
    """Reopen payee labeling without clearing bank data or transaction cache."""
    data.bill_setup_complete = False
    data.onboarding_progress.setup_complete = False
    data.merchant_roles.clear()
    _reset_checking_streams(data)
    refresh_onboarding_progress(data)
    return data


def reset_bill_setup(data: AppData) -> AppData:
    """Full reset: labels, transaction cache, sync cursor (bank link kept)."""
    data.bill_setup_complete = False
    data.onboarding_progress.setup_complete = False
    data.onboarding_progress.bills_labeled = False
    data.merchant_roles.clear()
    clear_item_cursors(data)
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
    refresh_onboarding_progress(data)
    return data


def complete_bill_setup(data: AppData) -> AppData:
    data.bill_setup_complete = True
    data.onboarding_progress.setup_complete = True
    if data.merchant_roles:
        data.onboarding_progress.bills_labeled = True
    refresh_onboarding_progress(data)
    return data


def heuristics_enabled(data: AppData) -> bool:
    return bool(data.bill_setup_complete)


def onboarding_status(data: AppData) -> dict[str, Any]:
    refresh_onboarding_progress(data)
    p = data.onboarding_progress
    linked = bank_linked(data)
    depository = has_depository_linked(data) if data.plaid_linked_accounts else False
    accounts_ready = bool(data.bill_label_account_ids) and depository
    labeled_count = len(data.merchant_roles)
    setup_complete = data.bill_setup_complete

    steps = [
        {
            "id": "connect",
            "label": "Connect bank",
            "done": p.bank_linked or linked,
        },
        {
            "id": "accounts",
            "label": "Choose accounts",
            "done": p.accounts_configured
            or (linked and (accounts_ready or depository)),
        },
        {
            "id": "label",
            "label": "Label payees",
            "done": p.bills_labeled or setup_complete or labeled_count > 0,
        },
        {
            "id": "finish",
            "label": "Finish setup",
            "done": p.setup_complete or setup_complete,
        },
    ]
    current = "connect"
    if linked:
        current = "accounts"
    if accounts_ready or (linked and depository and labeled_count > 0):
        current = "label"
    if setup_complete:
        current = "finish"

    show_welcome = (
        not p.welcome_dismissed
        and not setup_complete
        and not linked
    )

    return {
        "steps": steps,
        "current_step": current,
        "show_welcome": show_welcome,
        "show_setup_overlay": linked and not setup_complete,
        "bank_linked": linked,
        "setup_complete": setup_complete,
        "labeled_payee_count": labeled_count,
        "progress": p.model_dump(mode="json"),
    }