#!/usr/bin/env python3
"""Call Plaid transactions/get per credit card and compare to local cache (read-only)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.plaid_sync import plaid_client
from app.plaid_transactions_get import probe_credit_card_get_vs_cache
from app.store import load_app_data


def main() -> int:
    if not load_app_data.__module__:  # pragma: no cover
        pass
    data = load_app_data()
    if not data.plaid_items:
        print("No bank linked in saved app data.", file=sys.stderr)
        return 1
    result = probe_credit_card_get_vs_cache(data, plaid_client())
    print(json.dumps(result, indent=2))
    if result.get("transactions_get_can_help"):
        print("\n=> GET returns MORE than cache for at least one card id.", file=sys.stderr)
    else:
        print(
            "\n=> GET does not beat Sync cache — Plaid is not offering deeper card history.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())