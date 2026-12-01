from datetime import date

from app.models import AppData, CreditCardAccount, StreamOverride, StreamRecord

from app.stream_review import (
    apply_stream_patch,
    merge_plaid_streams,
    merge_stream,
    normalize_merchant,
    needs_review_count,
    parse_plaid_date,
    plaid_stream_to_record,
    account_display_label,
    reopen_auto_classifications,
    stream_belongs_to_checking,
)


def test_parse_plaid_date_object():
    d = date(2025, 6, 15)
    assert parse_plaid_date(d) == d
    rec = plaid_stream_to_record(
        {
            "stream_id": "d1",
            "description": "Test",
            "frequency": "monthly",
            "last_amount": {"amount": 10},
            "average_amount": {"amount": 10},
            "last_date": date(2025, 1, 1),
            "predicted_next_date": date(2025, 2, 1),
            "is_active": True,
            "status": "MATURE",
        },
        "outflow",
    )
    assert rec.next_date == date(2025, 2, 1)


def test_dismiss_persists():
    existing = StreamRecord(
        stream_id="s1",
        direction="outflow",
        description="Coffee",
        amount=5,
        frequency="weekly",
        review_status="confirmed",
        role="not_recurring",
        needs_review=False,
        user_confirmed=True,
    )
    incoming = plaid_stream_to_record(
        {
            "stream_id": "s1",
            "description": "Coffee",
            "frequency": "weekly",
            "last_amount": {"amount": 6},
            "average_amount": {"amount": 5.5},
            "last_date": "2025-01-01",
            "predicted_next_date": "2025-01-08",
            "is_active": True,
            "status": "MATURE",
        },
        "outflow",
    )
    merged = merge_stream(existing, incoming, [])
    assert merged.role == "not_recurring"
    assert merged.needs_review is False


def test_new_stream_pending():
    incoming = plaid_stream_to_record(
        {
            "stream_id": "new",
            "description": "Unknown",
            "frequency": "monthly",
            "last_amount": {"amount": 50},
            "average_amount": {"amount": 50},
            "last_date": "2025-01-01",
            "predicted_next_date": "2025-02-01",
            "is_active": True,
            "status": "MATURE",
        },
        "outflow",
    )
    merged = merge_stream(None, incoming, [])
    assert merged.review_status in ("pending", "auto_suggested")
    assert merged.role == "unclassified"
    assert merged.needs_review is True


def test_account_display_label_checking():
    data = AppData(
        checking_account_id="chk1",
        checking_account_name="Premier Checking",
        checking_account_mask="1234",
    )
    assert account_display_label(data, "chk1") == "Premier Checking ···1234"
    data.credit_cards.append(
        CreditCardAccount(account_id="cc1", name="Visa", mask="9999", source="plaid")
    )
    assert account_display_label(data, "cc1") == "Visa ···9999"


def test_stream_belongs_to_checking_excludes_credit_card():
    data = AppData(
        checking_account_id="chk1",
        credit_cards=[
            CreditCardAccount(account_id="cc1", name="Visa", source="plaid"),
        ],
    )
    chk = StreamRecord(
        stream_id="a",
        direction="outflow",
        account_id="chk1",
        amount=10,
        frequency="monthly",
    )
    cc = StreamRecord(
        stream_id="b",
        direction="outflow",
        account_id="cc1",
        amount=10,
        frequency="monthly",
    )
    assert stream_belongs_to_checking(data, chk)
    assert not stream_belongs_to_checking(data, cc)


def test_needs_review_count_ignores_credit_card_streams():
    data = AppData(checking_account_id="chk1")
    data.streams["c"] = StreamRecord(
        stream_id="c",
        direction="outflow",
        account_id="cc1",
        needs_review=True,
        frequency="monthly",
    )
    data.streams["d"] = StreamRecord(
        stream_id="d",
        direction="outflow",
        account_id="chk1",
        needs_review=True,
        frequency="monthly",
    )
    assert needs_review_count(data) == 1


def test_confirm_bill_stores_merchant_role():
    data = AppData()
    data.streams["x"] = StreamRecord(
        stream_id="x",
        direction="outflow",
        merchant_name="ACME Electric",
        description="ACME",
        amount=90,
        frequency="monthly",
        next_date=date(2025, 1, 1),
    )
    apply_stream_patch(data, "x", {"role": "bill"})
    assert data.merchant_roles.get(normalize_merchant("ACME Electric")) == "bill"


def test_blocklist_on_patch():
    data = AppData()
    data.streams["x"] = StreamRecord(
        stream_id="x",
        direction="outflow",
        merchant_name="Starbucks",
        description="SBUX",
        amount=10,
        frequency="weekly",
        next_date=date(2025, 1, 1),
    )
    apply_stream_patch(
        data,
        "x",
        {"role": "not_recurring", "block_merchant": True},
    )
    assert normalize_merchant("Starbucks") in data.merchant_blocklist


def test_merge_assigns_blocklisted():
    data = AppData(
        merchant_blocklist=[normalize_merchant("Netflix")],
        bill_setup_complete=True,
    )
    raw = {
        "stream_id": "n1",
        "merchant_name": "Netflix",
        "description": "NETFLIX",
        "frequency": "monthly",
        "last_amount": {"amount": 20},
        "average_amount": {"amount": 20},
        "last_date": "2025-01-01",
        "predicted_next_date": "2025-02-01",
        "is_active": True,
        "status": "MATURE",
    }
    data = merge_plaid_streams(data, [], [raw])
    assert data.streams["n1"].suggested_role == "not_recurring"
    assert data.streams["n1"].role == "unclassified"
    assert data.streams["n1"].needs_review is True


def test_patch_override_locks_schedule_and_survives_reopen():
    data = AppData()
    data.streams["x"] = StreamRecord(
        stream_id="x",
        direction="outflow",
        merchant_name="ACME Electric",
        description="ACME",
        amount=90,
        frequency="monthly",
        role="bill",
        review_status="confirmed",
        next_date=date(2025, 1, 1),
        user_confirmed=False,
    )
    apply_stream_patch(
        data,
        "x",
        {"override": {"amount": 75.0, "next_date": "2025-03-12", "cadence": "monthly"}},
    )
    s = data.streams["x"]
    assert s.override.schedule_locked is True
    assert s.user_confirmed is True
    assert s.override.amount == 75.0
    assert s.override.next_date == date(2025, 3, 12)
    reopen_auto_classifications(data)
    assert data.streams["x"].role == "bill"


def test_merge_keeps_confirmed_bill_when_schedule_locked():
    data = AppData(bill_setup_complete=True)
    data.streams["b1"] = StreamRecord(
        stream_id="b1",
        direction="outflow",
        merchant_name="ACME",
        description="ACME",
        amount=100,
        frequency="monthly",
        role="bill",
        review_status="confirmed",
        user_confirmed=False,
        override=StreamOverride(amount=88.0, schedule_locked=True),
    )
    raw = {
        "stream_id": "b1",
        "merchant_name": "ACME",
        "description": "ACME",
        "frequency": "monthly",
        "last_amount": {"amount": 100},
        "average_amount": {"amount": 100},
        "last_date": "2025-01-01",
        "predicted_next_date": "2025-02-01",
        "is_active": True,
        "status": "MATURE",
        "account_id": None,
    }
    data = merge_plaid_streams(data, [], [raw])
    assert data.streams["b1"].role == "bill"
    assert data.streams["b1"].override.amount == 88.0


def test_reopen_auto_classifications():
    data = AppData()
    data.streams["x"] = StreamRecord(
        stream_id="x",
        direction="inflow",
        description="Employer",
        amount=2000,
        frequency="biweekly",
        role="income",
        review_status="confirmed",
        needs_review=False,
        user_confirmed=False,
    )
    reopen_auto_classifications(data)
    s = data.streams["x"]
    assert s.role == "unclassified"
    assert s.needs_review is True
    assert s.review_status == "auto_suggested"


def test_entertainment_stream_needs_review():
    incoming = plaid_stream_to_record(
        {
            "stream_id": "n2",
            "merchant_name": "Netflix",
            "description": "NETFLIX",
            "frequency": "monthly",
            "personal_finance_category": {"detailed": "ENTERTAINMENT/MUSIC_AND_VIDEO"},
            "last_amount": {"amount": 20},
            "average_amount": {"amount": 20},
            "last_date": "2025-01-01",
            "predicted_next_date": "2025-02-01",
            "is_active": True,
            "status": "MATURE",
        },
        "outflow",
    )
    merged = merge_stream(None, incoming, [])
    assert merged.role == "unclassified"
    assert merged.needs_review is True
    assert merged.review_status != "confirmed"