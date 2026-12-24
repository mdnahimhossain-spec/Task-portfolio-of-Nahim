# AKIJ Task Manager

A multi-SBU task manager built from the Miro architecture spec (`SKILL.md`).
Local, single-user, no login — one board per SBU, a master dashboard, waiting-on,
ideas, weekly review and archive, with the `SBU-PROJECT-NN` ID system.

## Setup (one time)

1. Install Python 3.11+ (you have 3.12).
2. Install the packages:

   ```
   pip install -r requirements.txt
   ```

## Run

```
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open **http://127.0.0.1:8000** in your browser.
The app binds to `127.0.0.1` (this computer only) in version 1.

## First look (what to check)

- **Dashboard** — counts by SBU, due this week, escalations. Seeded: 30 tasks
  (Pending 26 · In Progress 1 · In Review 1 · Completed 1 · Blocked 1).
- **AAIL board** (sidebar) — five columns; drag a card or use the dropdown on it.
- **Registries** — add an SBU (e.g. `AMOT`) and its board appears in the sidebar
  automatically. The Task ID Log shows the next free number per project.
- **Waiting on / Ideas / Weekly review / Archive** — as specced.

## Daily use

- Add tasks with "Add task" on a board — the app assigns the ID (`AAIL-DEC-08`…),
  you never type one. IDs are never reused.
- Move cards by drag & drop (or the status dropdown — same thing).
- Park hand-offs in **Waiting on** with a chase date.
- On Monday, open **Weekly review**: Done/Slipped come prefilled, edit them,
  then **Finish review** — completed tasks move to Archive.

## Tests

```
python -m pytest tests
```

Covers: ID sequence never reused · seeding twice changes nothing ·
due-this-week/overdue date boundaries · review archives only Completed ·
a new SBU gets a board and dashboard counts.

## Database (Supabase)

The app stores everything in a **Supabase PostgreSQL database** (Mumbai region,
`task-manager-bd` project), shared by the local app and the deployed site —
type once, see it everywhere.

- Connection: `DATABASE_URL` environment variable (never committed — `run.bat`
  and `.env` are in `.gitignore`; on Vercel it lives in Project Settings →
  Environment Variables).
- Start locally with the database: double-click **`run.bat`** (or run
  `set DATABASE_URL=... & python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`).
- Without `DATABASE_URL` the app falls back to the local file `data/tasks.db`
  (used by the test suite).
- Supabase dashboard: **supabase.com/dashboard → mdnahimhossain-spec's Project**
  → Table Editor (view `sbu`, `project`, `person`, `task`, `waiting_on`, `idea`,
  `weekly_review`, `task_counter`).

## Backup

Everything now lives in Supabase (automatically backed up daily by Supabase).
You can also export anytime: Table Editor → each table → Export CSV.

## Deployed version (Vercel)

The boss-facing copy is deployed at **https://task-portfolio-of-nahim.vercel.app**
(repo: `mdnahimhossain-spec/Task-portfolio-of-Nahim`, auto-deploys on every push to `main`).

- The site is **password-protected** (`ACCESS_PASSWORD` env var). Sign in at `/login`
  with the access password; the session cookie lasts 7 days. `/logout` signs out.
- In Vercel → Project Settings → Build and Deployment, the **Framework Preset must stay "Other"**.
  If it is set to "FastAPI", Vercel replaces the entrypoint with its own preset and the site breaks.
- `api/index.py` normalizes the `/api/index` path Vercel rewrites to.
- The live site stores data in a temporary database (`/tmp`), so it resets when the
  serverless instance recycles. Treat it as a **view** for your boss — do real work
  in the local app, then push changes.
- Deployment Protection is off, so anyone with the link can view it.

## What changed vs. the spec

Nothing. The app follows `SKILL.md` exactly. Two notes for later (version 2 ideas,
not built yet):

1. Sharing with your boss over the internet (login + hosting) is out of scope for
   version 1, which is local-only by design.
2. The seed leaves task titles empty on purpose — fill them in on the board as you
   work, or ask to seed your real titles.
