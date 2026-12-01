# Setup guide

This doc assumes Windows and PowerShell. Path: `C:\Users\tbates\Python\Banking`.

---

## What is `.env`?

A file named `.env` in the project folder holds **passwords and API keys** the app reads at startup.  
You create it once by copying the template:

```powershell
cd C:\Users\tbates\Python\Banking
copy .env.example .env
```

Then open `.env` in Notepad or Cursor and fill in the values below. **Nothing** in `.env` is copied from this markdown file — you either **type** it or **paste from your terminal** after running a command.

---

## Step A — Get the app running locally (no bank, no cloud)

Do this first if you only want to try the planner UI and math.

1. **Virtual environment and packages**

   ```powershell
   cd C:\Users\tbates\Python\Banking
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Create `.env`** (if you have not already):

   ```powershell
   copy .env.example .env
   ```

3. **Login password** — you choose this yourself. In `.env` set, for example:

   ```env
   APP_PASSWORD=SomethingOnlyYouKnow
   ```

   That is what you type on the website’s sign-in screen. Plaid does not provide this value.

4. **SESSION_SECRET and TOKEN_FERNET_KEY** — the app generates random values. Run:

   ```powershell
   .\scripts\generate-secrets.ps1
   ```

   The script prints lines like:

   ```text
   SESSION_SECRET=abc123longrandom...
   TOKEN_FERNET_KEY=xyz789longrandom...
   ```

   **Copy those entire lines** from the PowerShell window into `.env` (replace any empty `SESSION_SECRET=` / `TOKEN_FERNET_KEY=` lines).

   | Variable | What it is |
   |----------|------------|
   | `SESSION_SECRET` | Signs your login cookie so nobody can forge it. |
   | `TOKEN_FERNET_KEY` | Encrypts the Plaid bank token in the database. |

   **If you prefer manual commands** (venv must be active, or use full path to `.venv\Scripts\python.exe`):

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print('SESSION_SECRET=' + secrets.token_urlsafe(32))"
   .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print('TOKEN_FERNET_KEY=' + Fernet.generate_key().decode())"
   ```

   Copy each **printed line** into `.env`.

5. **Leave Plaid and Neon blank** for now (optional lines can stay empty).

6. **Start the server**

   ```powershell
   .\.venv\Scripts\Activate.ps1
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```

7. Open http://127.0.0.1:8000 and sign in with `APP_PASSWORD`.

Without `DATABASE_URL`, your data lives **in memory** and disappears when you stop the server. That is fine for local testing.

---

## Step B — Connect a test bank (Plaid Sandbox)

Only when you want **Connect bank** / **Sync** to work.

1. Sign up: [https://dashboard.plaid.com](https://dashboard.plaid.com)
2. **Team settings → Keys**
3. Copy **Client ID** and **Sandbox** secret (not Production).
4. Put in `.env`:

   ```env
   PLAID_CLIENT_ID=paste-client-id-here
   PLAID_SECRET=paste-sandbox-secret-here
   PLAID_ENV=sandbox
   ```

5. Restart `uvicorn`.
6. In the app: **Connect bank** → use Plaid’s **Sandbox** test user (see [Plaid Sandbox docs](https://plaid.com/docs/sandbox/)).
7. **Sync** → **Review queue** → confirm real bills, dismiss junk.

**Bank link between sessions:** Plaid access tokens are stored encrypted inside your app data (`TOKEN_FERNET_KEY` required). For the link to survive server restarts or Vercel deploys, set **`DATABASE_URL`** (Neon) and keep the same `TOKEN_FERNET_KEY`. Each **Sync** refreshes balances, transaction history (up to ~6 months), and runs an automatic plan through the day after your next payday.

**Credit cards:** After sync, balances appear when your bank shares credit accounts in Plaid. If not, use **+ Add card manually** — pay-window suggestions work with manual balances too.

---

## Step C — Neon (only needed for Vercel / permanent storage)

**Why:** Vercel’s servers don’t keep a hard drive for your app. Without Neon, every deploy forgets your login session data, bank link, and bill list.

**What `DATABASE_URL` is:** A single connection string Neon gives you — like an address + username + password for one database in the cloud.

1. [https://neon.tech](https://neon.tech) → sign up → **Create project**
2. Dashboard → **Connect** → connection string → choose **Pooled**
3. Copy the string (starts with `postgresql://`).
4. Paste into `.env`:

   ```env
   DATABASE_URL=postgresql://user:password@ep-....neon.tech/neondb?sslmode=require
   ```

5. **SQL step (optional):** In Neon, open **SQL Editor**, paste and run:

   ```sql
   CREATE TABLE IF NOT EXISTS app_state (
       id TEXT PRIMARY KEY DEFAULT 'default',
       payload BYTEA NOT NULL,
       updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
   );
   ```

   If you skip this, the app tries to create the table on first save.

6. Restart `uvicorn`. Log in, change something, stop and start the server — data should still be there if `DATABASE_URL` is set.

---

## Step D — Deploy to Vercel

You do **not** need `npm` if you use the website (option 1). The CLI is optional.

### Option 1 — Vercel website (no Node.js / no npm)

1. Push this project to **GitHub** (or GitLab / Bitbucket) if it is not there yet.  
   If you do not use git yet: [https://github.com/new](https://github.com/new) → create a repo → upload the `Banking` folder.
2. Go to [https://vercel.com](https://vercel.com) → sign up → **Add New… → Project**.
3. **Import** your Git repository.
4. **Framework preset:** Other (or detect Python). **Root directory:** `.` (repo root).  
   Vercel should pick up `vercel.json` and `app/main.py` via `pyproject.toml` `[tool.vercel]`.
5. Before deploying, open **Environment Variables** and add every key from your `.env`:
   - `APP_PASSWORD`, `SESSION_SECRET`, `TOKEN_FERNET_KEY`, `APP_ORIGIN` (use placeholder `https://PLACEHOLDER.vercel.app` first if needed; update after first deploy)
   - `PLAID_*` if you use Plaid
   - **`DATABASE_URL`** (required on Vercel)
6. Click **Deploy**. When it finishes, copy your real URL (e.g. `https://cash-flow-xyz.vercel.app`).
7. Edit **Environment Variables** → set `APP_ORIGIN` to that exact `https://…` URL → **Redeploy** (Deployments → … → Redeploy).

### Option 2 — Vercel CLI (needs Node.js)

1. Install Node.js LTS from [https://nodejs.org](https://nodejs.org) (includes `npm`). Close and reopen PowerShell.
2. ```powershell
   npm i -g vercel
   cd C:\Users\tbates\Python\Banking
   vercel
   ```
3. Add env vars in the Vercel dashboard (same as option 1), then `vercel --prod`.

`DATABASE_URL` **must** be set on Vercel or data will not persist.

---

## Step E — Real bank (Plaid Production)

Not required for Sandbox testing. When you are ready for a real institution:

1. Plaid Dashboard → **Get Production access** or **Build → Keys → Request access** under Production.  
   Fill out their form (see Plaid help: [upgrade to Production](https://support.plaid.com/hc/en-us/articles/39917307426967)).
2. After approval, copy **Production** secret (not Sandbox).
3. Set `PLAID_ENV=production` and update `PLAID_SECRET` in Vercel and `.env`.
4. Redeploy.
5. Open the app → **Connect bank** again (old Sandbox link does not work) → **Sync** → **Review queue**.

---

## Quick reference: every `.env` variable

| Variable | Where the value comes from |
|----------|------------------------------|
| `APP_PASSWORD` | You type any password you want for the web login |
| `SESSION_SECRET` | Output of `.\scripts\generate-secrets.ps1` (or secrets command) |
| `TOKEN_FERNET_KEY` | Same script |
| `APP_ORIGIN` | `http://127.0.0.1:8000` locally; your `https://….vercel.app` in production |
| `PLAID_CLIENT_ID` | Plaid Dashboard → Keys |
| `PLAID_SECRET` | Plaid Dashboard → Keys (Sandbox or Production) |
| `PLAID_ENV` | `sandbox` or `production` |
| `DATABASE_URL` | Neon → pooled connection string |

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `No module named 'cryptography'` | Use `.venv\Scripts\python.exe` or run `.\scripts\generate-secrets.ps1` (creates venv if needed) |
| “paste-token-from-above” confusion | There is no token in this file — run the script and paste **terminal output** |
| 401 / logged out | Wrong `APP_PASSWORD`; or `SESSION_SECRET` changed (clears sessions) |
| Bank button missing | Set `PLAID_CLIENT_ID` and `PLAID_SECRET`, restart server |
| Data lost on Vercel | Set `DATABASE_URL` on Vercel and redeploy |
| Credit cards only show a few months in Metrics | **Sync** rebuilds cache from Plaid (730-day request). Check the yellow banner for per-card txn counts. If a card shows many txns “on legacy id” but Metrics is still short, use Plaid **Update accounts** (reconnect) with production keys. Dashboard should show `HISTORICAL_UPDATE_COMPLETE`. |
| `npm` not recognized | Use **Option 1** (vercel.com) or install Node from nodejs.org |