from datetime import date

from app.bill_list import merchant_on_bill_list, known_bill_norms
from app.models import AppData, ManualBill, StreamRecord
from app.transaction_discovery import transaction_review_items
from app.models import TransactionSnapshot


def test_known_bill_norms_manual():
    data = AppData(manual_bills=[ManualBill(id="1", desc="Pennymac", amt=900, day=1)])
    assert "pennymac" in known_bill_norms(data)


def test_review_skips_payees_on_bill_list():
    data = AppData(
        bill_setup_complete=True,
        checking_account_id="chk",
        transaction_import_account_ids=["chk"],
        manual_bills=[ManualBill(id="1", desc="Pennymac", amt=900, day=1)],
    )
    data.transaction_cache = [
        TransactionSnapshot(
            transaction_id="t1",
            date=date.today().isoformat(),
            amount=900,
            merchant_name="PENNYMAC",
            name="PENNYMAC",
            account_id="chk",
        )
    ]
    rows = transaction_review_items(data)
    assert len(rows) == 0