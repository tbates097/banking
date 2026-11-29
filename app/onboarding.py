from __future__ import annotations

from app.account_reconcile import is_linked_credit_card
from app.models import AppData
from app.stream_review import stream_belongs_to_checking


def reset_bill_setup(data: AppData) -> AppData:
    """Clear user bill/income classifications and reopen setup."""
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
    for s in data.streams.values():
        if not stream_belongs_to_checking(data, s):
            continue
        s.role = "unclassified"
        s.suggested_role = None
        s.review_status = "pending"
        s.needs_review = True
        s.user_confirmed = False
        s.updated_from_bank = False
    return data


def complete_bill_setup(data: AppData) -> AppData:
    data.bill_setup_complete = True
    return data


def heuristics_enabled(data: AppData) -> bool:
    return bool(data.bill_setup_complete)