"""SQLite database layer. Schema follows the Miro spec (SKILL.md)."""
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Bangladesh Standard Time: fixed UTC+6, no DST.
BDT = timezone(timedelta(hours=6))

SCHEMA = """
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
    owner_person_id INTEGER,
    due_date TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    archived_at TEXT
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


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path):
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def now_iso():
    return datetime.now(BDT).isoformat(timespec="seconds")


def today():
    return datetime.now(BDT).date()


def current_monday():
    d = today()
    return d - timedelta(days=d.weekday())
