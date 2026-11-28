# Cash Flow Planner

A password-protected cash-flow planner that projects checking balance, pay-window **safe-to-spend**, and savings goal affordability. Recurring bills can be imported from **Plaid** (with a review queue so false positives stay out of projections).

Derived from a single-file planner; extended with:

- Plaid Link + recurring transaction sync
- Stream review (confirm / dismiss / merchant blocklist)
- Savings goals (required vs affordable contributions)
- Hosted on **Vercel** with state in **Neon Postgres**

## Quick start (local)

See **[SETUP.md](SETUP.md)** for Plaid, Neon, secrets, and Vercel.

```powershell
cd C:\Users\tbates\Python\Banking
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
# Edit .env — minimum: APP_PASSWORD, SESSION_SECRET
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000

Without `DATABASE_URL`, state is kept in memory (fine for local dev only).

## Tests

```powershell
pytest
```

## Project layout

| Path | Purpose |
|------|---------|
| `app/main.py` | FastAPI routes |
| `app/planner.py` | Timeline & safe-to-spend math |
| `app/plaid_sync.py` | Plaid Link & sync |
| `app/stream_review.py` | Review queue merge logic |
| `app/store.py` | Neon persistence + token encryption |
| `app/static/index.html` | UI |