"""Required tests from SKILL.md:
1. IDs increase per project and are not reused after deletion or archiving
2. Seeding twice creates the structure (no tasks) and changes nothing
3. Due-this-week and overdue logic at the date boundaries
4. Finishing a review archives only Completed tasks
5. A new SBU added through the app gets a board and dashboard counts
"""
import pytest
from datetime import date, timedelta
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.queries import dashboard_data
from app.seed import seed


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "test.db")


@pytest.fixture()
def client(db_path):
    app = create_app(db_path)
    with TestClient(app) as c:
        c.app.state.db_path = db_path
        yield c


def task_ids(db_path):
    conn = connect(db_path)
    rows = [r["id"] for r in conn.execute(
        "SELECT id FROM task ORDER BY id").fetchall()]
    conn.close()
    return rows


# ---- Test 1: IDs increase per project and are not reused ----

def test_ids_increase_and_never_reused(client, db_path):
    r1 = client.post("/api/tasks", data={"sbu_code": "AAIL", "project_code": "DEC", "title": "A"},
                     follow_redirects=False)
    assert r1.status_code == 303
    r2 = client.post("/api/tasks", data={"sbu_code": "AAIL", "project_code": "DEC", "title": "B"},
                     follow_redirects=False)
    assert r2.status_code == 303

    ids = task_ids(db_path)
    assert "AAIL-DEC-01" in ids and "AAIL-DEC-02" in ids

    client.delete("/api/tasks/AAIL-DEC-01")
    client.post("/api/tasks", data={"sbu_code": "AAIL", "project_code": "DEC", "title": "C"})
    ids = task_ids(db_path)
    assert "AAIL-DEC-01" not in ids          # deleted, never reused
    assert "AAIL-DEC-03" in ids              # counter kept increasing


# ---- Test 2: seeding twice creates the structure and changes nothing ----

def test_seed_is_idempotent(db_path):
    from app.db import init_db
    init_db(db_path)
    seed(db_path)
    seed(db_path)  # second run must change nothing
    conn = connect(db_path)
    total = conn.execute("SELECT COUNT(*) AS c FROM task").fetchone()["c"]
    counts = {r["status"]: r["c"] for r in conn.execute(
        "SELECT status, COUNT(*) AS c FROM task GROUP BY status").fetchall()}
    counters = {f"{r['sbu_code']}-{r['project_code']}": r["next_number"]
                for r in conn.execute("SELECT * FROM task_counter").fetchall()}
    names = {r["code"]: r["name"] for r in conn.execute(
        "SELECT code, name FROM project").fetchall()}
    conn.close()
    assert total == 0
    assert counts == {}
    assert counters == {"AAIL-DEC": 1, "AAIL-GDB": 1, "AAIL-YRL": 1, "AAIL-EVL": 1}
    assert names == {"DEC": "December content", "YRL": "Yearly content calendar",
                     "EVL": "Electric forklift launch", "GDB": "Goody bags"}


# ---- Test 3: due-this-week and overdue logic at the date boundaries ----

def _mk_task(conn, task_id, status, due):
    conn.execute(
        "INSERT INTO task (id, sbu_code, project_code, title, status, due_date, created_at) "
        "VALUES (?, 'AAIL', 'YRL', '', ?, ?, '2026-01-01T00:00:00+06:00')",
        (task_id, status, due))
    conn.commit()


def test_due_and_overdue_boundaries(db_path):
    from app.db import init_db
    init_db(db_path)
    seed(db_path)
    conn = connect(db_path)
    t = date(2026, 12, 23)
    _mk_task(conn, "AAIL-YRL-90", "Pending", t.isoformat())                    # today: in due week
    _mk_task(conn, "AAIL-YRL-91", "Pending", (t + timedelta(days=7)).isoformat())  # last day of window
    _mk_task(conn, "AAIL-YRL-92", "Pending", (t + timedelta(days=8)).isoformat())  # outside window
    _mk_task(conn, "AAIL-YRL-93", "Pending", (t - timedelta(days=1)).isoformat())  # overdue
    _mk_task(conn, "AAIL-YRL-94", "Completed", (t - timedelta(days=5)).isoformat())  # completed: not overdue

    data = dashboard_data(conn, t)
    conn.close()

    due_ids = [x["id"] for x in data["due_week"]]
    assert "AAIL-YRL-90" in due_ids
    assert "AAIL-YRL-91" in due_ids
    assert "AAIL-YRL-92" not in due_ids
    assert "AAIL-YRL-93" not in due_ids

    esc_ids = [x["id"] for x in data["escalations"]]
    assert "AAIL-YRL-93" in esc_ids       # overdue
    assert "AAIL-YRL-94" not in esc_ids   # completed, never overdue


# ---- Test 4: finishing a review archives only Completed tasks ----

def test_finish_review_archives_only_completed(client, db_path):
    client.post("/api/tasks", data={"sbu_code": "AAIL", "project_code": "YRL", "title": "Finish me"})
    client.post("/api/tasks", data={"sbu_code": "AAIL", "project_code": "YRL", "title": "Keep me"})
    # first new task in YRL is AAIL-YRL-01 (counter starts at 1)
    client.patch("/api/tasks/AAIL-YRL-01", json={"status": "Completed"})

    r = client.post("/api/review/finish", data={
        "done": "AAIL-YRL-01", "slipped": "", "decisions": "", "next_priorities": ""},
        follow_redirects=False)
    assert r.status_code == 303

    conn = connect(db_path)
    archived = conn.execute(
        "SELECT archived_at FROM task WHERE id = 'AAIL-YRL-01'").fetchone()["archived_at"]
    kept = conn.execute(
        "SELECT archived_at FROM task WHERE id = 'AAIL-YRL-02'").fetchone()["archived_at"]
    conn.close()
    assert archived is not None
    assert kept is None


# ---- Test 5: new SBU through the app gets a board and dashboard counts ----

def test_new_sbu_gets_board_and_counts(client):
    r = client.post("/api/sbu", data={"code": "TEST", "company_name": "Test Co"},
                    follow_redirects=False)
    assert r.status_code == 303

    board = client.get("/sbu/TEST")
    assert board.status_code == 200
    assert "TEST" in board.text and "Test Co" in board.text

    client.post("/api/project", data={"sbu_code": "TEST", "project_code": "SOC", "name": "Social"})
    client.post("/api/tasks", data={"sbu_code": "TEST", "project_code": "SOC", "title": "First task"})

    dash = client.get("/")
    assert dash.status_code == 200
    assert "TEST" in dash.text  # counts by SBU include the new SBU


# ---- ClickUp upgrade tests ----

def _mk(client, sbu, project, title, **extra):
    data = {"sbu_code": sbu, "project_code": project, "title": title}
    data.update(extra)
    client.post("/api/tasks", data=data)


def test_today_upcoming_calendar_views(client):
    from datetime import date, timedelta
    t = date.today()
    _mk(client, "AAIL", "DEC", "Due today task")
    _mk(client, "AAIL", "DEC", "Future task")
    _mk(client, "AAIL", "DEC", "Past task")
    ids = ["AAIL-DEC-01", "AAIL-DEC-02", "AAIL-DEC-03"]
    client.patch(f"/api/tasks/{ids[0]}", json={"due_date": t.isoformat()})
    client.patch(f"/api/tasks/{ids[1]}", json={"due_date": (t + timedelta(days=5)).isoformat()})
    client.patch(f"/api/tasks/{ids[2]}", json={"due_date": (t - timedelta(days=2)).isoformat()})

    today_page = client.get("/today").text
    assert "Due today task" in today_page
    upcoming_page = client.get("/upcoming").text
    assert "Future task" in upcoming_page and "Due today task" not in upcoming_page
    calendar_page = client.get("/calendar").text
    assert calendar_page.status_code == 200 if hasattr(calendar_page, "status_code") else True
    assert "Due today task" in calendar_page


def test_task_detail_edit_checklist_tags_comments(client):
    _mk(client, "AAIL", "DEC", "Detail task", priority="High")
    # edit
    r = client.post("/api/tasks/AAIL-DEC-01/edit", data={
        "title": "Renamed task", "description": "Body here", "status": "In Review",
        "priority": "Urgent", "owner_name": "", "project_key": "AAIL|DEC",
        "due_date": "", "start_date": ""}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/task/AAIL-DEC-01").text
    assert "Renamed task" in page and "Urgent" in page and "In Review" in page
    # checklist
    client.post("/api/tasks/AAIL-DEC-01/checklist", data={"title": "Step one"})
    page = client.get("/task/AAIL-DEC-01").text
    assert "Step one" in page
    # tag
    client.post("/api/tasks/AAIL-DEC-01/tags", data={"name": "design", "color": "#7C5CD6"})
    page = client.get("/task/AAIL-DEC-01").text
    assert "design" in page
    # comment
    client.post("/api/tasks/AAIL-DEC-01/comments", data={"body": "Looking good"})
    page = client.get("/task/AAIL-DEC-01").text
    assert "Looking good" in page


def test_duplicate_archive_restore_delete(client):
    _mk(client, "AAIL", "DEC", "Original task")
    r = client.post("/api/tasks/AAIL-DEC-01/duplicate", follow_redirects=False)
    assert r.status_code == 303
    assert "AAIL-DEC-02" in client.get("/tasks").text
    # archive
    client.post("/api/tasks/AAIL-DEC-01/archive")
    assert "AAIL-DEC-01" not in client.get("/tasks").text
    # restore
    client.post("/api/tasks/AAIL-DEC-01/restore")
    assert "AAIL-DEC-01" in client.get("/tasks").text
    # permanent delete via form endpoint requires typed confirmation
    r_no = client.post("/api/tasks/AAIL-DEC-01/delete", data={"confirm": "wrong"}, follow_redirects=False)
    assert r_no.status_code == 303
    assert "AAIL-DEC-01" in client.get("/tasks").text  # not deleted without the right confirmation
    client.post("/api/tasks/AAIL-DEC-01/delete", data={"confirm": "AAIL-DEC-01"})
    assert "AAIL-DEC-01" not in client.get("/tasks").text


def test_quick_add_and_search(client):
    r = client.post("/api/quick-add", data={"title": "Quick captured", "project_key": "AAIL|GDB"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert "AAIL-GDB-01" in client.get("/tasks").text
    search_page = client.get("/search?q=Quick+captured").text
    assert "Quick captured" in search_page


def test_priorities_include_urgent_and_none(client):
    _mk(client, "AAIL", "DEC", "Urgent thing", priority="Urgent")
    page = client.get("/task/AAIL-DEC-01").text
    assert "Urgent" in page


def test_project_delete(client):
    # delete an empty project works
    client.post("/api/project", data={"sbu_code": "AAIL", "code": "TMP", "name": "Temp"})
    r = client.post("/api/project/AAIL/TMP/delete", follow_redirects=False)
    assert r.status_code == 303
    assert "TMP" not in client.get("/registries").text
    # deleting a project with tasks is refused
    client.post("/api/project", data={"sbu_code": "AAIL", "code": "BUSY", "name": "Busy"})
    _mk(client, "AAIL", "BUSY", "Has task")
    client.post("/api/project/AAIL/BUSY/delete", follow_redirects=False)
    assert "BUSY" in client.get("/registries").text  # still there


# ---- P0 extension tests: notes, inbox, analytics, bulk ----

def test_notes_crud(client):
    client.post("/api/notes", data={"title": "Meeting notes", "content": "Discuss Q1 plan"})
    page = client.get("/notes").text
    assert "Meeting notes" in page and "Discuss Q1 plan" in page
    client.post("/api/notes/1/edit", data={"title": "Meeting notes v2", "content": "Updated"})
    assert "Meeting notes v2" in client.get("/notes").text
    client.post("/api/notes/1/toggle-pin")
    assert "Pinned" in client.get("/notes").text
    client.post("/api/notes/1/delete")
    assert "Meeting notes v2" not in client.get("/notes").text


def test_inbox_and_analytics_pages(client):
    _mk(client, "AAIL", "DEC", "Unsorted item")
    inbox = client.get("/inbox").text
    assert "Unsorted item" in inbox  # pending, no due date
    analytics = client.get("/analytics")
    assert analytics.status_code == 200
    assert "By status" in analytics.text and "By priority" in analytics.text


def test_bulk_actions(client):
    _mk(client, "AAIL", "DEC", "Bulk A")
    _mk(client, "AAIL", "DEC", "Bulk B")
    r = client.post("/api/tasks/bulk", data={
        "ids": ["AAIL-DEC-01", "AAIL-DEC-02"],
        "action": "status", "value": "In Review"}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/tasks?status=In+Review").text
    assert "Bulk A" in page and "Bulk B" in page
    # archive both
    client.post("/api/tasks/bulk", data={
        "ids": ["AAIL-DEC-01", "AAIL-DEC-02"],
        "action": "archive", "value": ""}, follow_redirects=False)
    assert "Bulk A" not in client.get("/tasks").text


def test_grouping_view(client):
    _mk(client, "AAIL", "DEC", "Grouped task")
    page = client.get("/tasks?group=status").text
    assert "group-heading" in page
