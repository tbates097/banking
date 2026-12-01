from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

Cadence = Literal[
    "weekly",
    "biweekly",
    "semi_monthly",
    "monthly",
    "annually",
    "unknown",
]
StreamRole = Literal["bill", "income", "not_recurring", "ignored", "unclassified"]
ReviewStatus = Literal["pending", "confirmed", "auto_suggested"]


class StreamOverride(BaseModel):
    amount: float | None = None
    next_date: date | None = None
    cadence: Cadence | None = None
    acknowledged_update: bool = True
    schedule_locked: bool = False


class StreamRecord(BaseModel):
    stream_id: str
    account_id: str | None = None
    direction: Literal["inflow", "outflow"]
    description: str = ""
    merchant_name: str | None = None
    amount: float = 0.0
    average_amount: float = 0.0
    frequency: Cadence = "unknown"
    next_date: date | None = None
    last_date: date | None = None
    category: str | None = None
    plaid_status: str | None = None
    is_active: bool = True
    role: StreamRole = "unclassified"
    review_status: ReviewStatus = "pending"
    override: StreamOverride = Field(default_factory=StreamOverride)
    needs_review: bool = True
    updated_from_bank: bool = False
    suggested_role: StreamRole | None = None
    user_confirmed: bool = False


class TransactionSnapshot(BaseModel):
    transaction_id: str
    date: str
    amount: float
    merchant_name: str | None = None
    name: str = ""
    account_id: str | None = None
    pending: bool = False
    pfc_primary: str | None = None
    pfc_detailed: str | None = None


class ManualBill(BaseModel):
    id: str
    day: int = 1
    desc: str = ""
    amt: float = 0.0
    day_locked: bool = False


class CcPayment(BaseModel):
    date: str
    note: str = ""
    amt: float = 0.0


class PlaidLinkedAccount(BaseModel):
    account_id: str
    name: str = "Account"
    mask: str | None = None
    type: str = ""
    subtype: str | None = None
    txs_cached: int = 0
    plaid_item_id: str | None = None


class PlaidItemRecord(BaseModel):
    item_id: str
    access_token_enc: str
    institution_name: str = ""
    plaid_transactions_cursor: str | None = None
    last_transactions_sync_status: str | None = None
    linked_at: str | None = None


class OnboardingProgress(BaseModel):
    welcome_dismissed: bool = False
    bank_linked: bool = False
    accounts_configured: bool = False
    bills_labeled: bool = False
    setup_complete: bool = False


class CreditCardAccount(BaseModel):
    account_id: str
    name: str = "Credit card"
    mask: str | None = None
    balance: float = 0.0
    limit: float | None = None
    pay_priority: int = 0
    source: Literal["plaid", "manual"] = "manual"
    last_synced: str | None = None


class IncomeConfig(BaseModel):
    paycheck_amount: float = 0.0
    paycheck_next: str | None = None
    rental_amount: float = 0.0
    rental_day: int = 5
    extra_income: list[dict[str, Any]] = Field(default_factory=list)
    income_locked: bool = False


class SavingsGoal(BaseModel):
    id: str
    name: str = "Goal"
    target_amount: float = 0.0
    saved_so_far: float = 0.0
    target_date: str
    rhythm: Literal["payday", "monthly_day"] = "payday"
    monthly_day: int = 1
    planned_contribution: float | None = None
    active: bool = True


class AppData(BaseModel):
    balance: float = 0.0
    buffer: float = 500.0
    bill_grace_days: int = 3
    income: IncomeConfig = Field(default_factory=IncomeConfig)
    manual_bills: list[ManualBill] = Field(default_factory=list)
    cc_payments: list[CcPayment] = Field(default_factory=list)
    streams: dict[str, StreamRecord] = Field(default_factory=dict)
    merchant_blocklist: list[str] = Field(default_factory=list)
    goals: list[SavingsGoal] = Field(default_factory=list)
    credit_cards: list[CreditCardAccount] = Field(default_factory=list)
    plaid_access_token_enc: str | None = None
    plaid_item_id: str | None = None
    plaid_items: list[PlaidItemRecord] = Field(default_factory=list)
    onboarding_progress: OnboardingProgress = Field(default_factory=OnboardingProgress)
    checking_account_id: str | None = None
    checking_account_name: str | None = None
    checking_account_mask: str | None = None
    project_through: str | None = None
    plaid_transactions_cursor: str | None = None
    transactions_lookback_days: int = 730
    merchant_roles: dict[str, StreamRole] = Field(default_factory=dict)
    merchant_spending_categories: dict[str, str] = Field(default_factory=dict)
    bill_setup_complete: bool = False
    transaction_cache: list[TransactionSnapshot] = Field(default_factory=list)
    card_metrics_archive: list[TransactionSnapshot] = Field(default_factory=list)
    transaction_import_account_ids: list[str] = Field(default_factory=list)
    plaid_account_types: dict[str, Literal["depository", "credit"]] = Field(
        default_factory=dict
    )
    plaid_account_masks: dict[str, str] = Field(default_factory=dict)
    plaid_account_names: dict[str, str] = Field(default_factory=dict)
    plaid_linked_accounts: list[PlaidLinkedAccount] = Field(default_factory=list)
    last_plaid_sync_at: str | None = None
    bill_label_account_ids: list[str] = Field(default_factory=list)
    last_transactions_sync_status: str | None = None
    last_sync_transaction_stats: dict[str, Any] = Field(default_factory=dict)


class PlanInput(BaseModel):
    balance: float
    buffer: float
    bill_grace_days: int = 3
    income: IncomeConfig
    manual_bills: list[ManualBill]
    cc_payments: list[CcPayment]
    credit_cards: list[CreditCardAccount] = Field(default_factory=list)
    streams: list[StreamRecord]
    goals: list[SavingsGoal] = Field(default_factory=list)
    project_through: str
    bill_setup_complete: bool = False