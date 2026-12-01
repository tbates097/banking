from __future__ import annotations

import secrets
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.auth import (
    clear_session,
    read_session,
    require_auth,
    set_session,
)
from app.config import app_password_configured, get_settings
from app.models import AppData, PlanInput
from app.planner import (
    compute_plan,
    plan_input_from_app,
    project_through_after_next_payday,
)
from app.onboarding import (
    complete_bill_setup,
    dismiss_welcome,
    mark_accounts_configured,
    onboarding_status,
    refresh_onboarding_progress,
    reopen_bill_labels,
    reset_bill_setup,
)
from app.plaid_items import bank_linked, ensure_plaid_items, find_item
from app.transaction_discovery import (
    apply_merchant_patch,
    merchant_review_items,
    review_diagnostics,
    transaction_review_items,
)
from app.plaid_accounts import linked_accounts_payload
from app.plaid_sync import (
    create_link_token,
    exchange_public_token,
    store_token,
    sync_from_plaid,
)
from app.spending_metrics import (
    apply_spending_merchant_patch,
    spending_metrics_payload,
    spending_review_count,
    spending_review_items,
)
from app.stream_review import apply_stream_patch, needs_review_count
from app.store import decrypt_token, load_app_data_flexible, save_app_data_flexible

STATIC = Path(__file__).parent / "static"

app = FastAPI(title="Cash Flow Planner")

if STATIC.exists():
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


class LoginBody(BaseModel):
    password: str


class StateBody(BaseModel):
    data: dict[str, Any]


class ExchangeBody(BaseModel):
    public_token: str
    link_mode: Literal["new_institution", "add_institution", "first_link"] | None = None
    institution_name: str | None = None


class StreamPatch(BaseModel):
    role: str | None = None
    acknowledge_update: bool | None = None
    block_merchant: bool | None = None
    override: dict[str, Any] | None = None


class MerchantPatch(BaseModel):
    role: str


class SpendingCategoryPatch(BaseModel):
    category: str


class BillLabelAccountsBody(BaseModel):
    account_ids: list[str]


class LinkTokenBody(BaseModel):
    mode: Literal["update_accounts", "new_institution", "add_institution"] | None = None
    item_id: str | None = None


@app.get("/")
def index():
    html = STATIC / "index.html"
    if html.exists():
        return FileResponse(html)
    return JSONResponse({"message": "UI not found"})


def _passwords_match(attempt: str, expected: str) -> bool:
    attempt = attempt.strip()
    expected = expected.strip()
    if len(attempt) != len(expected):
        return False
    return secrets.compare_digest(attempt, expected)


@app.post("/api/login")
def login(body: LoginBody, response: Response, request: Request):
    settings = get_settings()
    if not _passwords_match(body.password, settings.app_password):
        hint = (
            "Password does not match APP_PASSWORD on the server."
            if app_password_configured()
            else "Wrong password. APP_PASSWORD may be unset: try changeme, or set APP_PASSWORD on Vercel (Production) and redeploy."
        )
        raise HTTPException(status_code=401, detail=hint)
    set_session(response, {"authenticated": True}, request)
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    clear_session(response)
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    sess = read_session(request)
    return {
        "authenticated": bool(sess and sess.get("authenticated")),
        "app_password_env_set": app_password_configured(),
    }


def _auth(request: Request) -> None:
    require_auth(request)


@app.get("/api/state")
def get_state(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    return {
        "data": data.model_dump(mode="json"),
        "needs_review_count": needs_review_count(data),
        "plaid_configured": get_settings().plaid_configured,
        "linked_accounts": linked_accounts_payload(data),
        "onboarding": onboarding_status(data),
    }


@app.put("/api/state")
def put_state(body: StateBody, request: Request):
    _auth(request)
    data = AppData.model_validate(body.data)
    save_app_data_flexible(data)
    return {"ok": True}


@app.get("/api/streams")
def list_streams(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    streams = [s.model_dump(mode="json") for s in data.streams.values()]
    streams.sort(key=lambda s: (not s["needs_review"], s.get("description", "")))
    return {
        "streams": streams,
        "needs_review_count": needs_review_count(data),
        "merchant_blocklist": data.merchant_blocklist,
    }


@app.patch("/api/streams/{stream_id}")
def patch_stream(stream_id: str, body: StreamPatch, request: Request):
    _auth(request)
    data = load_app_data_flexible()
    try:
        rec = apply_stream_patch(
            data,
            stream_id,
            body.model_dump(exclude_none=True),
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Stream not found")
    save_app_data_flexible(data)
    return {
        "stream": rec.model_dump(mode="json"),
        "needs_review_count": needs_review_count(data),
    }


@app.post("/api/plaid/link-token")
def plaid_link_token(request: Request, body: LinkTokenBody | None = None):
    _auth(request)
    if not get_settings().plaid_configured:
        raise HTTPException(status_code=400, detail="Plaid not configured")
    data = load_app_data_flexible()
    ensure_plaid_items(data)
    mode = (body.mode if body and body.mode else None) or "update_accounts"
    access: str | None = None
    if mode == "update_accounts" and bank_linked(data):
        item_id = body.item_id if body else None
        item = find_item(data, item_id) if item_id else None
        if not item and data.plaid_items:
            item = data.plaid_items[0]
        if item:
            plain = decrypt_token(item.access_token_enc)
            if plain:
                access = plain
        if not access and data.plaid_access_token_enc:
            plain = decrypt_token(data.plaid_access_token_enc)
            if plain:
                access = plain
    if mode == "update_accounts" and not access:
        mode = "new_institution"
    link_mode = "update_accounts" if mode == "update_accounts" and access else "new_institution"
    return {
        "link_token": create_link_token(
            access_token=access, link_mode=link_mode
        ),
        "update_mode": link_mode == "update_accounts",
        "link_mode": mode,
    }


@app.post("/api/plaid/exchange")
def plaid_exchange(body: ExchangeBody, request: Request):
    _auth(request)
    access, item_id = exchange_public_token(body.public_token)
    data = load_app_data_flexible()
    ensure_plaid_items(data)
    link_mode = body.link_mode or ("first_link" if not bank_linked(data) else "new_institution")
    inst = (body.institution_name or "").strip()
    replace = link_mode != "add_institution"
    data = store_token(
        data, access, item_id, institution_name=inst, replace=replace
    )
    data.onboarding_progress.bank_linked = True
    if link_mode == "add_institution":
        pass
    else:
        data.bill_setup_complete = False
        data.onboarding_progress.setup_complete = False
        from app.plaid_items import clear_item_cursors

        clear_item_cursors(data)
        data.transaction_cache = []
    sync_error: str | None = None
    sync_warnings: list[str] = []
    try:
        result = sync_from_plaid(data)
        data = result.data
        sync_warnings = list(result.warnings)
    except Exception as e:
        sync_error = str(e)
    refresh_onboarding_progress(data)
    save_app_data_flexible(data)
    payload: dict[str, Any] = {
        "ok": True,
        "item_id": item_id,
        "link_mode": link_mode,
        "bill_setup_complete": data.bill_setup_complete,
        "data": data.model_dump(mode="json"),
        "sync_ok": sync_error is None,
        "onboarding": onboarding_status(data),
        "linked_accounts": linked_accounts_payload(data),
    }
    if sync_error:
        payload["sync_error"] = sync_error
        payload["warnings"] = [
            f"Bank linked, but the first sync failed: {sync_error}. Use Sync on the main screen.",
        ]
    elif sync_warnings:
        payload["warnings"] = sync_warnings
        payload["linked_accounts"] = linked_accounts_payload(data)
    return payload


@app.post("/api/plaid/sync")
def plaid_sync(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    try:
        result = sync_from_plaid(data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    data = result.data
    horizon = project_through_after_next_payday(data.income)
    data.project_through = horizon.isoformat()
    plan_payload: dict[str, Any] | None = None
    plan_error: str | None = None
    try:
        plan_payload = compute_plan(plan_input_from_app(data))
    except ValueError as e:
        plan_error = str(e)
    save_app_data_flexible(data)
    merchant_review = merchant_review_items(data)
    tx_review = transaction_review_items(data)
    return {
        "ok": True,
        "needs_review_count": needs_review_count(data),
        "warnings": result.warnings,
        "credit_cards_from_plaid": result.credit_cards_from_plaid,
        "data": data.model_dump(mode="json"),
        "merchant_review": merchant_review,
        "transaction_review": tx_review,
        "review_diagnostics": review_diagnostics(data),
        "linked_accounts": linked_accounts_payload(data),
        "onboarding": onboarding_status(data),
        "plan": plan_payload,
        "plan_error": plan_error,
    }


@app.get("/api/plaid/connection")
def plaid_connection(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    return {
        **linked_accounts_payload(data),
        "onboarding": onboarding_status(data),
    }


@app.post("/api/plaid/probe-card-history")
def plaid_probe_card_history(request: Request):
    """Compare transactions/get vs Sync cache for each credit card (read-only)."""
    _auth(request)
    data = load_app_data_flexible()
    if not bank_linked(data):
        raise HTTPException(status_code=400, detail="Bank not connected")
    from app.plaid_sync import plaid_client
    from app.plaid_transactions_get import probe_credit_card_get_vs_cache
    try:
        return probe_credit_card_get_vs_cache(data, plaid_client())
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/plaid/bill-accounts")
def patch_bill_label_accounts(body: BillLabelAccountsBody, request: Request):
    _auth(request)
    data = load_app_data_flexible()
    cc = {c.account_id for c in data.credit_cards if c.account_id}
    pick = set(body.account_ids)
    data.bill_label_account_ids = [
        a.account_id
        for a in data.plaid_linked_accounts
        if a.account_id in pick
        and a.type == "depository"
        and a.account_id not in cc
    ]
    data = mark_accounts_configured(data)
    refresh_onboarding_progress(data)
    save_app_data_flexible(data)
    return {
        "ok": True,
        "bill_label_account_ids": data.bill_label_account_ids,
        "linked_accounts": linked_accounts_payload(data),
        "transaction_review": transaction_review_items(data),
        "review_diagnostics": review_diagnostics(data),
        "onboarding": onboarding_status(data),
    }


@app.get("/api/merchants/review")
def merchants_review(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    return {
        "merchants": merchant_review_items(data),
        "needs_review_count": needs_review_count(data),
    }


@app.post("/api/onboarding/complete")
def onboarding_complete(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    data = complete_bill_setup(data)
    plan_payload: dict[str, Any] | None = None
    try:
        plan_payload = compute_plan(plan_input_from_app(data))
    except ValueError:
        plan_payload = None
    save_app_data_flexible(data)
    return {
        "ok": True,
        "bill_setup_complete": True,
        "data": data.model_dump(mode="json"),
        "plan": plan_payload,
        "onboarding": onboarding_status(data),
        "transaction_review": transaction_review_items(data),
        "needs_review_count": needs_review_count(data),
    }


@app.get("/api/onboarding/status")
def onboarding_status_route(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    return onboarding_status(data)


@app.post("/api/onboarding/dismiss-welcome")
def onboarding_dismiss_welcome(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    data = dismiss_welcome(data)
    save_app_data_flexible(data)
    return {"ok": True, "onboarding": onboarding_status(data)}


@app.post("/api/onboarding/reopen-labels")
def onboarding_reopen_labels(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    data = reopen_bill_labels(data)
    save_app_data_flexible(data)
    return {
        "ok": True,
        "bill_setup_complete": False,
        "data": data.model_dump(mode="json"),
        "transaction_review": transaction_review_items(data),
        "review_diagnostics": review_diagnostics(data),
        "linked_accounts": linked_accounts_payload(data),
        "onboarding": onboarding_status(data),
        "needs_review_count": needs_review_count(data),
    }


@app.post("/api/onboarding/reset")
def onboarding_reset(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    data = reset_bill_setup(data)
    save_app_data_flexible(data)
    return {
        "ok": True,
        "bill_setup_complete": False,
        "data": data.model_dump(mode="json"),
        "transaction_review": transaction_review_items(data),
        "review_diagnostics": review_diagnostics(data),
        "linked_accounts": linked_accounts_payload(data),
        "onboarding": onboarding_status(data),
        "needs_review_count": needs_review_count(data),
    }


@app.get("/api/transactions/review")
def transactions_review(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    save = False
    from app.transaction_discovery import checking_transactions

    if data.transaction_cache and not checking_transactions(data):
        from app.account_reconcile import reconcile_accounts_from_transactions

        data, _ = reconcile_accounts_from_transactions(data, [])
        save = True
    if save:
        save_app_data_flexible(data)
    return {
        "transactions": transaction_review_items(data),
        "diagnostics": review_diagnostics(data),
        "linked_accounts": linked_accounts_payload(data),
        "needs_review_count": needs_review_count(data),
    }


@app.patch("/api/merchants/{norm}")
def patch_merchant(norm: str, body: MerchantPatch, request: Request):
    _auth(request)
    data = load_app_data_flexible()
    try:
        data, rec = apply_merchant_patch(data, norm, body.role)  # type: ignore[arg-type]
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    plan_payload: dict[str, Any] | None = None
    try:
        plan_payload = compute_plan(plan_input_from_app(data))
    except ValueError:
        plan_payload = None
    save_app_data_flexible(data)
    return {
        "ok": True,
        "stream": rec.model_dump(mode="json") if rec else None,
        "needs_review_count": needs_review_count(data),
        "merchant_review": merchant_review_items(data),
        "transaction_review": transaction_review_items(data),
        "review_diagnostics": review_diagnostics(data),
        "plan": plan_payload,
        "data": data.model_dump(mode="json"),
    }


@app.get("/api/spending/metrics")
def get_spending_metrics(
    request: Request,
    month: str | None = Query(None),
    account_id: str | None = Query(None),
):
    _auth(request)
    data = load_app_data_flexible()
    return spending_metrics_payload(
        data,
        table_month=month,
        table_account_id=account_id,
    )


@app.get("/api/spending/review")
def get_spending_review(request: Request):
    _auth(request)
    data = load_app_data_flexible()
    return {
        "merchants": spending_review_items(data),
        "unreviewed_count": spending_review_count(data),
        "metrics": spending_metrics_payload(data),
    }


@app.patch("/api/spending/merchants/{norm}")
def patch_spending_merchant(norm: str, body: SpendingCategoryPatch, request: Request):
    _auth(request)
    data = load_app_data_flexible()
    try:
        data = apply_spending_merchant_patch(data, norm, body.category)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    save_app_data_flexible(data)
    return {
        "ok": True,
        "data": data.model_dump(mode="json"),
        "metrics": spending_metrics_payload(data),
    }


@app.post("/api/plan")
def plan(body: PlanInput, request: Request):
    _auth(request)
    try:
        result = compute_plan(body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return result


@app.post("/api/goals")
def add_goal(request: Request):
    _auth(request)
    return {"id": str(uuid.uuid4())}