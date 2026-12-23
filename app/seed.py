"""Idempotent seed: creates the SBU and project structure only (no tasks).
The user enters tasks gradually through the app. Running the seed twice
changes nothing, and it never touches tasks the user has created."""
from .db import connect

PROJECT_CODES = ["DEC", "GDB", "YRL", "EVL"]
PROJECT_NAMES = {
    "DEC": "December content",
    "YRL": "Yearly content calendar",
    "EVL": "Electric forklift launch",
    "GDB": "Goody bags",
}


def seed(db_path):
    conn = connect(db_path)
    cur = conn.cursor()

    cur.execute(
        "INSERT OR IGNORE INTO sbu (code, company_name, status) "
        "VALUES ('AAIL', 'Akij Automobile Industries Ltd.', 'Active')")
    for pcode in PROJECT_CODES:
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

    conn.commit()
    conn.close()
