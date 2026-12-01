from __future__ import annotations

from app.bill_schedule import bill_matches_merchant
from app.models import AppData, ManualBill
from app.stream_review import normalize_merchant


def known_bill_norms(data: AppData) -> set[str]:
    norms: set[str] = set()
    for b in data.manual_bills:
        n = normalize_merchant(b.desc)
        if n:
            norms.add(n)
    for s in data.streams.values():
        if s.role != "bill":
            continue
        if s.review_status not in ("confirmed",) and not s.user_confirmed:
            continue
        n = normalize_merchant(s.merchant_name or s.description)
        if n:
            norms.add(n)
    return norms


def merchant_on_bill_list(data: AppData, norm: str, display_name: str = "") -> bool:
    if not norm:
        return False
    if norm in known_bill_norms(data):
        return True
    pseudo = ManualBill(id="", desc=display_name or norm, amt=0, day=1)
    for b in data.manual_bills:
        if bill_matches_merchant(b, norm, display_name):
            return True
    for s in data.streams.values():
        if s.role != "bill":
            continue
        pseudo.desc = s.merchant_name or s.description or ""
        if bill_matches_merchant(
            pseudo, norm, s.merchant_name or s.description or ""
        ):
            return True
    return False