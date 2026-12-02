from __future__ import annotations

import json
import logging
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings
from app.models import AppData

log = logging.getLogger(__name__)

DEFAULT_ID = "default"


def _fernet() -> Fernet | None:
    key = get_settings().token_fernet_key.strip()
    if not key:
        return None
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_token(plain: str) -> str:
    f = _fernet()
    if not f:
        return plain
    return f.encrypt(plain.encode()).decode()


def decrypt_token(cipher: str) -> str:
    f = _fernet()
    if not f:
        return cipher
    try:
        return f.decrypt(cipher.encode()).decode()
    except InvalidToken:
        log.warning("Could not decrypt Plaid token")
        return ""


def _connect():
    import psycopg

    return psycopg.connect(get_settings().database_url)


def ensure_table() -> None:
    if not get_settings().db_configured:
        return
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_state (
                    id TEXT PRIMARY KEY DEFAULT 'default',
                    payload BYTEA NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        conn.commit()


def load_app_data() -> AppData:
    settings = get_settings()
    if not settings.db_configured:
        return AppData()
    ensure_table()
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM app_state WHERE id = %s", (DEFAULT_ID,)
            )
            row = cur.fetchone()
    if not row:
        return AppData()
    raw = row[0]
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    data = json.loads(raw.decode("utf-8"))
    return normalize_app_data(AppData.model_validate(data))


def normalize_app_data(data: AppData) -> AppData:
    if data.transactions_lookback_days < 730:
        if data.plaid_transactions_cursor or any(
            item.plaid_transactions_cursor for item in data.plaid_items
        ):
            data.plaid_transactions_cursor = None
            for item in data.plaid_items:
                item.plaid_transactions_cursor = None
        data.transactions_lookback_days = 730
    from app.plaid_items import ensure_plaid_items

    ensure_plaid_items(data)
    from app.account_reconcile import heal_plaid_account_types, is_linked_credit_card

    heal_plaid_account_types(data)
    from app.plaid_accounts import remember_plaid_account_metadata

    remember_plaid_account_metadata(data)
    from app.card_metrics_archive import (
        merge_card_metrics_archive,
        seed_card_metrics_archive_from_cache,
    )

    data = seed_card_metrics_archive_from_cache(data)
    data = merge_card_metrics_archive(data)
    if data.transaction_import_account_ids:
        data.transaction_import_account_ids = [
            i
            for i in data.transaction_import_account_ids
            if i and not is_linked_credit_card(data, i)
        ]
    if data.transaction_cache:
        from app.account_reconcile import (
            is_linked_credit_card,
            reconcile_accounts_from_transactions,
        )

        needs_reconcile = False
        if data.checking_account_id and is_linked_credit_card(
            data, data.checking_account_id
        ):
            needs_reconcile = True
        ids = set(data.transaction_import_account_ids or [])
        if data.checking_account_id:
            ids.add(data.checking_account_id)
        cached = {t.account_id for t in data.transaction_cache if t.account_id}
        if ids and cached and not cached.intersection(ids):
            needs_reconcile = True
        if needs_reconcile:
            data, _ = reconcile_accounts_from_transactions(data, [])
    for bill in data.manual_bills:
        if (bill.desc or "").strip() or bill.amt > 0:
            bill.day_locked = True
    return data


def save_app_data(data: AppData) -> None:
    if not get_settings().db_configured:
        raise RuntimeError("DATABASE_URL is not configured")
    ensure_table()
    payload = data.model_dump(mode="json")
    blob = json.dumps(payload).encode("utf-8")
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_state (id, payload, updated_at)
                VALUES (%s, %s, NOW())
                ON CONFLICT (id) DO UPDATE
                SET payload = EXCLUDED.payload, updated_at = NOW()
                """,
                (DEFAULT_ID, blob),
            )
        conn.commit()


_memory: AppData | None = None


def load_app_data_flexible() -> AppData:
    global _memory
    if get_settings().db_configured:
        return load_app_data()
    if _memory is None:
        _memory = AppData()
    return normalize_app_data(_memory.model_copy(deep=True))


def save_app_data_flexible(data: AppData) -> None:
    global _memory
    if get_settings().db_configured:
        save_app_data(data)
    else:
        _memory = data.model_copy(deep=True)