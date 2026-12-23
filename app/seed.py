"""Idempotent seed: running it twice changes nothing."""
from .db import connect, now_iso

SIZES = {"DEC": 7, "GDB": 7, "YRL": 8, "EVL": 8}
PROJECT_NAMES = {
    "DEC": "December content",
    "YRL": "Yearly content calendar",
    "EVL": "Electric forklift launch",
    "GDB": "Goody bags",
}
SPECIAL = {
    ("DEC", 2): "In Progress",
    ("GDB", 7): "In Review",
    ("YRL", 1): "Completed",
    ("EVL", 8): "Blocked",
}


def seed(db_path):
    conn = connect(db_path)
    cur = conn.cursor()

    cur.execute(
        "INSERT OR IGNORE INTO sbu (code, company_name, status) "
        "VALUES ('AAIL', 'Akij Automobile Industries Ltd.', 'Active')")
    for pcode in SIZES:
        cur.execute(
            "INSERT OR IGNORE INTO project (sbu_code, code, status) "
            "VALUES ('AAIL', ?, 'Active')", (pcode,))
        cur.execute(
            "INSERT OR IGNORE INTO task_counter (sbu_code, project_code, next_number) "
            "VALUES ('AAIL', ?, 1)", (pcode,))
        # Fill project names where still empty (idempotent; never overwrites
        # a name the user set themselves).
        cur.execute(
            "UPDATE project SET name = ? "
            "WHERE sbu_code = 'AAIL' AND code = ? AND name = ''",
            (PROJECT_NAMES[pcode], pcode))

    total = cur.execute("SELECT COUNT(*) AS c FROM task").fetchone()["c"]
    if total == 0:
        now = now_iso()
        for pcode, n in SIZES.items():
            for i in range(1, n + 1):
                status = SPECIAL.get((pcode, i), "Pending")
                completed = now if status == "Completed" else None
                cur.execute(
                    "INSERT INTO task "
                    "(id, sbu_code, project_code, title, description, status, created_at, completed_at) "
                    "VALUES (?, 'AAIL', ?, '', '', ?, ?, ?)",
                    (f"AAIL-{pcode}-{i:02d}", pcode, status, now, completed))
        for pcode, n in SIZES.items():
            cur.execute(
                "UPDATE task_counter SET next_number = ? "
                "WHERE sbu_code = 'AAIL' AND project_code = ?", (n + 1, pcode))

    conn.commit()
    conn.close()
