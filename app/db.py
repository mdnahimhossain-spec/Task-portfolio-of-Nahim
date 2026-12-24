"""Database layer.

Two backends behind one interface:
  - PostgreSQL (Supabase) when the target is a postgres:// DSN
  - SQLite otherwise (local file, used by the test suite)

All callers keep using conn.execute(sql, args) with "?" placeholders and
"INSERT OR IGNORE"; the Postgres adapter translates them on the fly.
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
    from psycopg2.pool import ThreadedConnectionPool
    HAS_PSYCOPG = True
except ImportError:  # pragma: no cover
    HAS_PSYCOPG = False

# Bangladesh Standard Time: fixed UTC+6, no DST.
BDT = timezone(timedelta(hours=6))

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS sbu (
    code TEXT PRIMARY KEY,
    company_name TEXT NOT NULL DEFAULT '',
    lead_person_id INTEGER,
    status TEXT NOT NULL DEFAULT 'Active'
);
CREATE TABLE IF NOT EXISTS project (
    sbu_code TEXT NOT NULL REFERENCES sbu(code),
    code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    owner_person_id INTEGER,
    status TEXT NOT NULL DEFAULT 'Active',
    PRIMARY KEY (sbu_code, code)
);
CREATE TABLE IF NOT EXISTS person (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    sbu_code TEXT,
    contact TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS task_counter (
    sbu_code TEXT NOT NULL,
    project_code TEXT NOT NULL,
    next_number INTEGER NOT NULL,
    PRIMARY KEY (sbu_code, project_code)
);
CREATE TABLE IF NOT EXISTS task (
    id TEXT PRIMARY KEY,
    sbu_code TEXT NOT NULL,
    project_code TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Pending',
    priority TEXT NOT NULL DEFAULT 'None',
    owner_person_id INTEGER,
    due_date TEXT,
    start_date TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    archived_at TEXT,
    updated_at TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS waiting_on (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES person(id),
    asked_date TEXT,
    chase_date TEXT,
    resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS idea (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    sbu_code TEXT,
    created_at TEXT NOT NULL,
    promoted_task_id TEXT
);
CREATE TABLE IF NOT EXISTS weekly_review (
    week_start TEXT PRIMARY KEY,
    done TEXT NOT NULL DEFAULT '',
    slipped TEXT NOT NULL DEFAULT '',
    decisions TEXT NOT NULL DEFAULT '',
    next_priorities TEXT NOT NULL DEFAULT ''
);
"""

NEW_COLUMNS = [
    ("priority", "TEXT NOT NULL DEFAULT 'None'"),
    ("start_date", "TEXT"),
    ("updated_at", "TEXT"),
    ("sort_order", "INTEGER NOT NULL DEFAULT 0"),
]

NEW_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS checklist_item (
    id {pk},
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    is_completed INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS comment (
    id {pk},
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    body TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tag (
    id {pk},
    name TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS task_tag (
    task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, tag_id)
);
CREATE TABLE IF NOT EXISTS note (
    id {pk},
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    pinned_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);
"""

SCHEMA_PG = SCHEMA_SQLITE.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")


def is_pg(target):
    return isinstance(target, str) and target.startswith("postgres")


# ---------------- Postgres adapter ----------------

class PgCursor:
    """Cursor wrapper that translates SQLite-flavoured SQL on the fly."""

    def __init__(self, cur):
        self._cur = cur

    @staticmethod
    def translate(sql):
        s = sql.replace("?", "%s")
        if "INSERT OR IGNORE INTO" in s:
            s = s.replace("INSERT OR IGNORE INTO", "INSERT INTO").rstrip().rstrip(";")
            s += " ON CONFLICT DO NOTHING"
        return s

    def execute(self, sql, args=()):
        self._cur.execute(self.translate(sql), args)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount


class PgConn:
    """A pooled Postgres connection. close() returns the connection to the
    pool instead of closing it, so page loads reuse warm connections (the
    local app opens several connections per page — this removes the per-request
    handshake that made every page take ~5 seconds)."""

    backend = "pg"

    def __init__(self, pool):
        self._pool = pool
        self._raw = pool.getconn()

    def _cursor(self):
        return self._raw.cursor(cursor_factory=RealDictCursor)

    def _retry(self):
        self._pool.putconn(self._raw, close=True)
        self._raw = self._pool.getconn()

    def execute(self, sql, args=()):
        try:
            return PgCursor(self._cursor()).execute(sql, args)
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            self._retry()
            return PgCursor(self._cursor()).execute(sql, args)

    def cursor(self):
        try:
            return PgCursor(self._cursor())
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            self._retry()
            return PgCursor(self._cursor())

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._pool.putconn(self._raw)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self._raw.commit()
        else:
            self._raw.rollback()
        return False


# ---------------- shared API ----------------

_pg_pools = {}


def connect(target):
    if is_pg(target):
        if not HAS_PSYCOPG:
            raise RuntimeError("psycopg2 is not installed — run: pip install psycopg2-binary")
        pool = _pg_pools.get(target)
        if pool is None:
            pool = ThreadedConnectionPool(
                1, 5, target, connect_timeout=15, sslmode="require")
            _pg_pools[target] = pool
        return PgConn(pool)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(target):
    if is_pg(target):
        conn = connect(target)
        for stmt in SCHEMA_PG.split(";"):
            stmt = stmt.strip()
            if stmt:
                conn.execute(stmt)
        conn.commit()
        conn.close()
        migrate(target)
        return
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(target)
    conn.executescript(SCHEMA_SQLITE)
    conn.commit()
    conn.close()
    migrate(target)


def migrate(target):
    """Additive migrations only: new columns and new tables. Never drops data."""
    conn = connect(target)
    if is_pg(target):
        cols = {r["column_name"] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'task'").fetchall()}
        pk = "SERIAL PRIMARY KEY"
    else:
        cols = {r["name"] for r in conn.execute(
            "PRAGMA table_info(task)").fetchall()}
        pk = "INTEGER PRIMARY KEY AUTOINCREMENT"
    for name, ddl in NEW_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE task ADD COLUMN {name} {ddl}")
            conn.commit()
    for stmt in NEW_TABLES_SQL.format(pk=pk).split(";"):
        stmt = stmt.strip()
        if stmt:
            conn.execute(stmt)
    conn.commit()
    conn.close()


def insert_person_get_id(conn, name):
    """Insert a person and return the new id, on either backend."""
    if getattr(conn, "backend", "") == "pg":
        with conn:
            cur = conn.execute(
                "INSERT INTO person (name) VALUES (?) RETURNING id", (name,))
            return cur.fetchone()["id"]
    with conn:
        cur = conn.execute("INSERT INTO person (name) VALUES (?)", (name,))
        return cur.lastrowid


def now_iso():
    return datetime.now(BDT).isoformat(timespec="seconds")


def today():
    return datetime.now(BDT).date()


def current_monday():
    d = today()
    return d - timedelta(days=d.weekday())
