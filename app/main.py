"""Multi-SBU Task Manager — FastAPI app.

Follows the SKILL.md spec from the owner's Miro board.
Run: python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
"""
import os
import hashlib
import hmac
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List
from urllib.parse import urlencode, quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware

from .db import connect, init_db, now_iso, today, current_monday, insert_person_get_id, BDT
from .queries import dashboard_data, group_by_month, month_label
from .seed import seed

BASE = Path(__file__).resolve().parent
STATUSES = ["Completed", "In Progress", "In Review", "Pending", "Blocked"]
PRIORITIES = ["Urgent", "High", "Medium", "Low", "None"]
PRIORITY_ORDER = {p: i for i, p in enumerate(PRIORITIES)}
SLUGS = {
    "Pending": "pending", "In Progress": "in-progress", "In Review": "in-review",
    "Completed": "completed", "Blocked": "blocked",
}
PRIORITY_SLUGS = {
    "Urgent": "urgent", "High": "high", "Medium": "medium", "Low": "low", "None": "none",
}


def _prio_key(t):
    return PRIORITY_ORDER.get(t.get("priority", "None"), len(PRIORITIES))


def _due_key(t):
    return t.get("due_date") or "9999-99-99"


def redirect_with(url, message):
    return RedirectResponse(url + "?" + urlencode({"message": message}), status_code=303)


def greeting():
    hour = datetime.now(BDT).hour
    if hour < 12:
        return "Good morning"
    if hour < 17:
        return "Good afternoon"
    return "Good evening"


def fmt_d(s):
    """ISO date -> '24 Dec'."""
    if not s or not isinstance(s, str):
        return "—"
    try:
        d = date.fromisoformat(s[:10])
    except ValueError:
        return s
    txt = d.strftime("%d %b")
    return txt[1:] if txt.startswith("0") else txt


def fmt_dt(s):
    """ISO datetime -> '24 Dec, 3:32 pm'."""
    if not s or not isinstance(s, str):
        return "—"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return s
    txt = dt.strftime("%d %b, %I:%M %p")
    if txt.startswith("0"):
        txt = txt[1:]
    return txt.replace(" 0", " ")


def _auth_token():
    secret = os.environ.get("SECRET_KEY", "dev-secret")
    return hmac.new(secret.encode(), b"auth", hashlib.sha256).hexdigest()


# ---------------- registry cache (fewer DB round-trips) ----------------
# SBUs, projects and people change rarely, so they are cached per database
# for a very short time. This removes 2-3 sequential queries from every page.
_REG_TTL = 1.5  # seconds
_reg_cache = {}  # db_path -> {"t": ts, "sbus": [...], "projects": [...], "people": [...], "sbu_names": {...}}


def get_registry(db_path):
    now = time.time()
    entry = _reg_cache.get(db_path)
    if entry is None or now - entry["t"] > _REG_TTL:
        conn = connect(db_path)
        entry = {
            "t": now,
            "sbus": conn.execute(
                "SELECT * FROM sbu WHERE status = 'Active' ORDER BY code").fetchall(),
            "projects": conn.execute(
                "SELECT * FROM project WHERE status = 'Active' "
                "ORDER BY sbu_code, code").fetchall(),
            "people": conn.execute(
                "SELECT * FROM person ORDER BY name").fetchall(),
            "sbu_names": {r["code"]: r["company_name"] for r in conn.execute(
                "SELECT code, company_name FROM sbu").fetchall()},
        }
        conn.close()
        _reg_cache[db_path] = entry
    return entry


def bust_registry(db_path):
    """Invalidate the registry cache after writes (edits show instantly)."""
    _reg_cache.pop(db_path, None)


def _auth_ok(request):
    pw = os.environ.get("ACCESS_PASSWORD", "")
    if not pw:
        return True  # auth disabled
    return request.cookies.get("tm_auth") == _auth_token()


class AuthGate(BaseHTTPMiddleware):
    """Require the session cookie on every page and write (C1)."""

    async def dispatch(self, request, call_next):
        pw = os.environ.get("ACCESS_PASSWORD", "")
        path = request.url.path
        if pw and path != "/login" and path != "/sw.js" \
                and path != "/manifest.webmanifest" \
                and not path.startswith("/static"):
            if not _auth_ok(request):
                return RedirectResponse(
                    "/login?next=" + quote(path), status_code=302)
        return await call_next(request)


def create_task(conn, sbu_code, project_code, title="", description=""):
    """Assign the next ID from task_counter and insert, in one transaction (Rules 1–3)."""
    with conn:
        counter = conn.execute(
            "SELECT next_number FROM task_counter "
            "WHERE sbu_code = ? AND project_code = ?",
            (sbu_code, project_code)).fetchone()
        if counter is None:
            conn.execute(
                "INSERT INTO task_counter (sbu_code, project_code, next_number) "
                "VALUES (?, ?, 1)", (sbu_code, project_code))
            n = 1
        else:
            n = counter["next_number"]
        task_id = f"{sbu_code}-{project_code}-{n:02d}"
        conn.execute(
            "UPDATE task_counter SET next_number = ? "
            "WHERE sbu_code = ? AND project_code = ?",
            (n + 1, sbu_code, project_code))
        conn.execute(
            "INSERT INTO task (id, sbu_code, project_code, title, description, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'Pending', ?)",
            (task_id, sbu_code, project_code, title, description, now_iso()))
    return task_id


def create_app(db_path=None):
    if db_path is None:
        env_url = os.environ.get("DATABASE_URL", "")
        if env_url:
            db_path = env_url
        elif os.environ.get("VERCEL"):
            db_path = "/tmp/tasks.db"
        else:
            db_path = str(BASE.parent / "data" / "tasks.db")
    init_db(db_path)
    seed(db_path)

    app = FastAPI(title="Multi-SBU Task Manager")
    app.state.db_path = db_path
    app.add_middleware(AuthGate)
    app.add_middleware(GZipMiddleware, minimum_size=800)
    app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
    templates = Jinja2Templates(directory=str(BASE / "templates"))
    templates.env.filters["fmt_d"] = fmt_d
    templates.env.filters["fmt_dt"] = fmt_dt

    def render(request, name, ctx, page, current_sbu=None):
        reg = get_registry(request.app.state.db_path)
        ctx.update(
            sbus=reg["sbus"], quick_projects=reg["projects"], page=page, current_sbu=current_sbu,
            message=request.query_params.get("message", ""),
            STATUSES=STATUSES, SLUGS=SLUGS,
            PRIORITIES=PRIORITIES, PRIORITY_SLUGS=PRIORITY_SLUGS)
        return templates.TemplateResponse(request, name, ctx)

    def task_meta(conn):
        """Owners, project names and SBU names from the registry cache."""
        reg = get_registry(app.state.db_path)
        owners = {r["id"]: r["name"] for r in reg["people"]}
        projects = {f"{r['sbu_code']}|{r['code']}": (r["name"] or r["code"]) for r in reg["projects"]}
        return owners, projects, reg["sbu_names"]

    # ---------------- Login (C1) ----------------

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        if _auth_ok(request):
            return RedirectResponse("/", status_code=302)
        return templates.TemplateResponse(request, "login.html", {
            "error": request.query_params.get("error", ""),
            "next": request.query_params.get("next", "/"),
        })

    @app.post("/login")
    def login_submit(password: str = Form(""),
                     next_: str = Form("/", alias="next")):
        pw = os.environ.get("ACCESS_PASSWORD", "")
        if not pw or password != pw:
            return RedirectResponse(
                "/login?error=Wrong+password&next=" + quote(next_), status_code=302)
        resp = RedirectResponse(next_ if next_.startswith("/") else "/", status_code=302)
        resp.set_cookie(
            "tm_auth", _auth_token(), max_age=7 * 86400,
            httponly=True, samesite="lax")
        return resp

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/login", status_code=302)
        resp.delete_cookie("tm_auth")
        return resp

    # ---------------- PWA service worker (root scope) ----------------

    @app.get("/sw.js")
    def sw_js():
        return FileResponse(
            BASE / "static" / "sw.js", media_type="application/javascript")

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(
            BASE / "static" / "manifest.webmanifest",
            media_type="application/manifest+json")

    # ---------------- Master Dashboard ----------------

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        conn = connect(app.state.db_path)
        t = today()
        t_iso = t.isoformat()
        tom_iso = (t + timedelta(days=1)).isoformat()
        week_start = (t - timedelta(days=t.weekday())).isoformat()

        tasks = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL").fetchall()]
        counts, totals = {}, {}
        open_tasks = completed_week = overdue_n = 0
        trend = {}
        focus, blocked = [], []
        for r in tasks:
            counts.setdefault(r["sbu_code"], {})[r["status"]] = counts.setdefault(
                r["sbu_code"], {}).get(r["status"], 0) + 1
            totals[r["status"]] = totals.get(r["status"], 0) + 1
            if r["status"] != "Completed":
                open_tasks += 1
            if r["completed_at"] and r["completed_at"] >= week_start:
                completed_week += 1
            if r["status"] == "Blocked":
                blocked.append(r)
            if r["status"] != "Completed" and r["due_date"]:
                if r["due_date"] < t_iso:
                    overdue_n += 1
                    focus.append({**r, "tag": "Overdue"})
                elif r["due_date"] == t_iso:
                    focus.append({**r, "tag": "Today"})
                elif r["due_date"] == tom_iso:
                    focus.append({**r, "tag": "Tomorrow"})
        for back in range(6, -1, -1):
            day = (t - timedelta(days=back)).isoformat()
            trend[day] = sum(1 for r in tasks if (r["completed_at"] or "").startswith(day))
        focus.sort(key=lambda x: {"Overdue": 0, "Today": 1, "Tomorrow": 2}[x["tag"]])

        rows = [dict(r) for r in conn.execute(
            "SELECT p.sbu_code, p.code, p.name, p.owner_person_id, p.status, "
            "COALESCE(t.c, 0) AS c, COALESCE(t.d, 0) AS d "
            "FROM project p LEFT JOIN ("
            "  SELECT project_code, COUNT(*) c, "
            "  SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) d "
            "  FROM task WHERE archived_at IS NULL GROUP BY project_code"
            ") t ON t.project_code = p.code "
            "WHERE p.status = 'Active' ORDER BY p.sbu_code, p.code").fetchall()]
        proj_progress = [
            {"p": {"sbu_code": r["sbu_code"], "code": r["code"], "name": r["name"],
                   "owner_person_id": r["owner_person_id"], "status": r["status"]},
             "total": r["c"], "done": r["d"]}
            for r in rows]
        sbu_names = get_registry(app.state.db_path)["sbu_names"]
        conn.close()

        data = {"counts": counts, "totals": totals, "overdue": overdue_n,
                "total": len(tasks), "escalations": blocked, "due_week": []}
        return render(request, "dashboard.html", {
            "data": data, "sbu_names": sbu_names, "today": t,
            "completed_week": completed_week, "open_tasks": open_tasks,
            "trend": trend, "proj_progress": proj_progress,
            "focus": focus, "blocked": blocked,
            "greeting": greeting(),
        }, "dashboard")

    # ---------------- ClickUp-style views (shared task records) ----------------

    @app.get("/today", response_class=HTMLResponse)
    def today_view(request: Request):
        conn = connect(app.state.db_path)
        t = today().isoformat()
        overdue = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND status != 'Completed' "
            "AND due_date IS NOT NULL AND due_date < ? ORDER BY due_date, id", (t,)).fetchall()]
        due_today = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND status != 'Completed' "
            "AND due_date = ? ORDER BY id", (t,)).fetchall()]
        done_today = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND completed_at LIKE ? ORDER BY id",
            (t + "%",)).fetchall()]
        owners, projects, sbu_names = task_meta(conn)
        conn.close()
        return render(request, "today.html", {
            "overdue": overdue, "due_today": due_today, "done_today": done_today,
            "owners": owners, "projects": projects, "sbu_names": sbu_names,
            "today": t,
        }, "today")

    @app.get("/upcoming", response_class=HTMLResponse)
    def upcoming_view(request: Request):
        conn = connect(app.state.db_path)
        t = today().isoformat()
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND status != 'Completed' "
            "AND due_date IS NOT NULL AND due_date > ? ORDER BY due_date, id", (t,)).fetchall()]
        owners, projects, sbu_names = task_meta(conn)
        conn.close()
        groups = {}
        for r in rows:
            groups.setdefault(r["due_date"], []).append(r)
        return render(request, "upcoming.html", {
            "groups": groups, "owners": owners, "projects": projects,
            "sbu_names": sbu_names, "today": t,
        }, "upcoming")

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar_view(request: Request):
        import calendar as cal_mod
        year, month = today().year, today().month
        ym = request.query_params.get("month", "")
        if ym and len(ym.split("-")) == 2:
            try:
                year, month = (int(x) for x in ym.split("-"))
            except ValueError:
                pass
        conn = connect(app.state.db_path)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND due_date IS NOT NULL "
            "AND due_date LIKE ?", (f"{year:04d}-{month:02d}-%",)).fetchall()]
        by_day = {}
        for r in rows:
            by_day.setdefault(r["due_date"], []).append(r)
        owners, projects, sbu_names = task_meta(conn)
        conn.close()
        cal = cal_mod.Calendar(firstweekday=6)  # Saturday-first weeks
        weeks = [w for w in cal.monthdatescalendar(year, month)]
        prev_m, prev_y = (month - 1, year) if month > 1 else (12, year - 1)
        next_m, next_y = (month + 1, year) if month < 12 else (1, year + 1)
        month_label = datetime(year, month, 1).strftime("%B %Y")
        return render(request, "calendar.html", {
            "weeks": weeks, "by_day": by_day, "year": year, "month": month,
            "month_label": month_label, "today": today().isoformat(),
            "prev": f"{prev_y:04d}-{prev_m:02d}", "next": f"{next_y:04d}-{next_m:02d}",
            "owners": owners, "projects": projects, "sbu_names": sbu_names,
        }, "calendar")

    @app.get("/tasks", response_class=HTMLResponse)
    def tasks_list(request: Request):
        conn = connect(app.state.db_path)
        q = request.query_params.get("q", "").strip()
        status_f = request.query_params.get("status", "").strip()
        proj_f = request.query_params.get("project", "").strip()
        sbu_f = request.query_params.get("sbu", "").strip()
        prio_f = request.query_params.get("priority", "").strip()
        sort = request.query_params.get("sort", "due")
        order = request.query_params.get("order", "asc")
        sql = "SELECT * FROM task WHERE archived_at IS NULL"
        args = []
        open_f = request.query_params.get("open", "").strip()
        overdue_f = request.query_params.get("overdue", "").strip()
        due_today_f = request.query_params.get("due_today", "").strip()
        if q:
            sql += " AND (title LIKE ? OR id LIKE ?)"
            args += [f"%{q}%", f"%{q}%"]
        if status_f:
            sql += " AND status = ?"
            args.append(status_f)
        if open_f == "1":
            sql += " AND status != 'Completed'"
        if overdue_f == "1":
            sql += " AND due_date IS NOT NULL AND due_date < ? AND status != 'Completed'"
            args.append(today().isoformat())
        if due_today_f == "1":
            sql += " AND due_date = ? AND status != 'Completed'"
            args.append(today().isoformat())
        if proj_f:
            sql += " AND project_code = ?"
            args.append(proj_f)
        if sbu_f:
            sql += " AND sbu_code = ?"
            args.append(sbu_f)
        if prio_f:
            sql += " AND priority = ?"
            args.append(prio_f)
        sql += " ORDER BY due_date IS NULL, due_date, id"
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        if sort == "priority":
            rows.sort(key=lambda t: (_prio_key(t), _due_key(t), t["id"]))
        elif sort == "created":
            rows.sort(key=lambda t: (t["created_at"] or "", t["id"]))
        elif sort == "title":
            rows.sort(key=lambda t: (t["title"].lower(), t["id"]))
        if order == "desc":
            rows.reverse()
        group = request.query_params.get("group", "").strip()
        groups = []
        if group == "status":
            for s in STATUSES:
                bucket = [t for t in rows if t["status"] == s]
                if bucket:
                    groups.append({"label": s, "kind": "status", "items": bucket})
        elif group == "priority":
            for p in PRIORITIES:
                bucket = [t for t in rows if t["priority"] == p]
                if bucket:
                    groups.append({"label": p, "kind": "priority", "items": bucket})
        elif group == "project":
            seen = {}
            for t in rows:
                seen.setdefault(t["project_code"], []).append(t)
            for code, bucket in sorted(seen.items()):
                groups.append({"label": code, "kind": "project", "items": bucket})
        else:
            groups = [{"label": None, "kind": "flat", "items": rows}]
        projects_all = get_registry(app.state.db_path)["projects"]
        sbus_all = get_registry(app.state.db_path)["sbus"]
        owners, projects, sbu_names = task_meta(conn)
        conn.close()
        return render(request, "tasks.html", {
            "tasks": rows, "groups": groups, "projects_all": projects_all, "sbus_all": sbus_all,
            "owners": owners, "projects": projects, "sbu_names": sbu_names,
            "q": q, "status_f": status_f, "proj_f": proj_f, "sbu_f": sbu_f,
            "prio_f": prio_f, "sort": sort, "order": order, "group": group,
            "today": today().isoformat(),
        }, "tasks")

    @app.get("/projects", response_class=HTMLResponse)
    def projects_index(request: Request):
        conn = connect(app.state.db_path)
        t_iso = today().isoformat()
        projects = [dict(r) for r in conn.execute(
            "SELECT * FROM project WHERE status = 'Active' ORDER BY sbu_code, code").fetchall()]
        stats = {r["project_code"]: (r["c"], r["d"] or 0, r["o"] or 0) for r in conn.execute(
            "SELECT project_code, COUNT(*) c, "
            "SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) d, "
            "SUM(CASE WHEN status != 'Completed' AND due_date IS NOT NULL "
            "AND due_date < ? THEN 1 ELSE 0 END) o "
            "FROM task WHERE archived_at IS NULL GROUP BY project_code",
            (t_iso,)).fetchall()}
        cards = []
        for p in projects:
            total_n, done_n, overdue_n = stats.get(p["code"], (0, 0, 0))
            cards.append({"p": p, "total": total_n, "done": done_n, "overdue": overdue_n})
        sbu_names = get_registry(app.state.db_path)["sbu_names"]
        conn.close()
        return render(request, "projects.html", {
            "cards": cards, "sbu_names": sbu_names,
        }, "projects")

    @app.get("/search", response_class=HTMLResponse)
    def search_view(request: Request):
        q = request.query_params.get("q", "").strip()
        results = {"tasks": [], "projects": [], "notes": []}
        if q:
            conn = connect(app.state.db_path)
            results["tasks"] = [dict(r) for r in conn.execute(
                "SELECT * FROM task WHERE archived_at IS NULL AND (title LIKE ? OR id LIKE ?) "
                "ORDER BY due_date IS NULL, due_date, id LIMIT 50", (f"%{q}%", f"%{q}%")).fetchall()]
            results["projects"] = [dict(r) for r in conn.execute(
                "SELECT * FROM project WHERE name LIKE ? OR code LIKE ? ORDER BY sbu_code, code LIMIT 20",
                (f"%{q}%", f"%{q}%")).fetchall()]
            results["notes"] = [dict(r) for r in conn.execute(
                "SELECT * FROM note WHERE title LIKE ? OR content LIKE ? ORDER BY updated_at DESC LIMIT 20",
                (f"%{q}%", f"%{q}%")).fetchall()]
            owners, projects, sbu_names = task_meta(conn)
            conn.close()
        else:
            owners, projects, sbu_names = {}, {}, {}
        return render(request, "search.html", {
            "q": q, "results": results, "owners": owners, "projects": projects,
            "sbu_names": sbu_names,
        }, "search")

    # ---------------- Notes ----------------

    @app.get("/notes", response_class=HTMLResponse)
    def notes_view(request: Request):
        conn = connect(app.state.db_path)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM note ORDER BY pinned_at IS NULL, pinned_at DESC, "
            "COALESCE(updated_at, created_at) DESC, id DESC").fetchall()]
        conn.close()
        return render(request, "notes.html", {"notes": rows}, "notes")

    @app.post("/api/notes")
    def add_note(title: str = Form(""), content: str = Form("")):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "INSERT INTO note (title, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (title, content, now_iso(), now_iso()))
        conn.close()
        return redirect_with("/notes", "Note saved.")

    @app.post("/api/notes/{note_id}/edit")
    def edit_note(note_id: int, title: str = Form(""), content: str = Form("")):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "UPDATE note SET title = ?, content = ?, updated_at = ? WHERE id = ?",
                (title, content, now_iso(), note_id))
        conn.close()
        return redirect_with("/notes", "Note updated.")

    @app.post("/api/notes/{note_id}/toggle-pin")
    def toggle_pin(note_id: int):
        conn = connect(app.state.db_path)
        row = conn.execute("SELECT pinned_at FROM note WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(404, "Note not found")
        with conn:
            conn.execute(
                "UPDATE note SET pinned_at = ? WHERE id = ?",
                (None if row["pinned_at"] else now_iso(), note_id))
        conn.close()
        return redirect_with("/notes", "Note pin toggled.")

    @app.post("/api/notes/{note_id}/delete")
    def delete_note(note_id: int):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute("DELETE FROM note WHERE id = ?", (note_id,))
        conn.close()
        return redirect_with("/notes", "Note deleted.")

    # ---------------- Inbox (unsorted capture) ----------------

    @app.get("/inbox", response_class=HTMLResponse)
    def inbox_view(request: Request):
        conn = connect(app.state.db_path)
        unsorted = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND status = 'Pending' "
            "AND due_date IS NULL ORDER BY created_at DESC, id DESC").fetchall()]
        recent_done = [dict(r) for r in conn.execute(
            "SELECT * FROM task WHERE archived_at IS NULL AND status = 'Completed' "
            "ORDER BY completed_at DESC LIMIT 5").fetchall()]
        owners, projects, sbu_names = task_meta(conn)
        conn.close()
        return render(request, "inbox.html", {
            "unsorted": unsorted, "recent_done": recent_done,
            "owners": owners, "projects": projects, "sbu_names": sbu_names,
        }, "inbox")

    # ---------------- Analytics ----------------

    @app.get("/analytics", response_class=HTMLResponse)
    def analytics_view(request: Request):
        conn = connect(app.state.db_path)
        t = today()
        days = [t - timedelta(days=i) for i in range(13, -1, -1)]
        trend = []
        for d in days:
            n = conn.execute(
                "SELECT COUNT(*) c FROM task WHERE completed_at LIKE ?",
                (d.isoformat() + "%",)).fetchone()["c"]
            trend.append({"day": d.isoformat(), "n": n})
        status_counts = [dict(r) for r in conn.execute(
            "SELECT status, COUNT(*) c FROM task WHERE archived_at IS NULL "
            "GROUP BY status ORDER BY status").fetchall()]
        priority_counts = [dict(r) for r in conn.execute(
            "SELECT priority, COUNT(*) c FROM task WHERE archived_at IS NULL "
            "GROUP BY priority ORDER BY priority").fetchall()]
        total = conn.execute(
            "SELECT COUNT(*) c FROM task WHERE archived_at IS NULL").fetchone()["c"]
        completed = conn.execute(
            "SELECT COUNT(*) c FROM task WHERE archived_at IS NULL AND status = 'Completed'").fetchone()["c"]
        overdue = conn.execute(
            "SELECT COUNT(*) c FROM task WHERE archived_at IS NULL AND status != 'Completed' "
            "AND due_date IS NOT NULL AND due_date < ?", (t.isoformat(),)).fetchone()["c"]
        projects = [dict(r) for r in conn.execute(
            "SELECT * FROM project WHERE status = 'Active' ORDER BY sbu_code, code").fetchall()]
        proj_counts = {r["project_code"]: (r["c"], r["d"] or 0) for r in conn.execute(
            "SELECT project_code, COUNT(*) c, "
            "SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) d "
            "FROM task WHERE archived_at IS NULL GROUP BY project_code").fetchall()}
        proj_progress = [
            {"p": p, "total": proj_counts.get(p["code"], (0, 0))[0],
             "done": proj_counts.get(p["code"], (0, 0))[1]}
            for p in projects]
        conn.close()
        max_n = max([x["n"] for x in trend] + [1])
        max_status = max([r["c"] for r in status_counts] + [1])
        max_prio = max([r["c"] for r in priority_counts] + [1])
        rate = round(completed / total * 100) if total else 0
        return render(request, "analytics.html", {
            "trend": trend, "status_counts": status_counts,
            "priority_counts": priority_counts, "proj_progress": proj_progress,
            "total": total, "completed": completed, "overdue": overdue,
            "rate": rate, "max_n": max_n, "max_status": max_status, "max_prio": max_prio,
            "today": t,
        }, "analytics")

    # ---------------- Settings ----------------

    @app.get("/settings", response_class=HTMLResponse)
    def settings_view(request: Request):
        return render(request, "settings.html", {}, "settings")

    # ---------------- Bulk actions ----------------

    @app.post("/api/tasks/bulk")
    def bulk_tasks(ids: List[str] = Form(...), action: str = Form(...), value: str = Form("")):
        conn = connect(app.state.db_path)
        ids = [i for i in ids if i]
        if not ids:
            conn.close()
            return redirect_with("/tasks", "Select at least one task.")
        n = 0
        with conn:
            if action == "status" and value in STATUSES:
                for tid in ids:
                    cur = conn.execute(
                        "UPDATE task SET status = ?, completed_at = CASE WHEN ? = 'Completed' "
                        "THEN COALESCE(completed_at, ?) END, updated_at = ? WHERE id = ?",
                        (value, value, now_iso(), now_iso(), tid))
                    n += cur.rowcount
            elif action == "priority" and value in PRIORITIES:
                for tid in ids:
                    cur = conn.execute(
                        "UPDATE task SET priority = ?, updated_at = ? WHERE id = ?",
                        (value, now_iso(), tid))
                    n += cur.rowcount
            elif action == "archive":
                for tid in ids:
                    cur = conn.execute(
                        "UPDATE task SET archived_at = ? WHERE id = ?", (now_iso(), tid))
                    n += cur.rowcount
            elif action == "delete":
                if value != "DELETE":
                    conn.close()
                    return redirect_with(
                        "/tasks",
                        "Bulk delete needs confirmation — pick 'Delete permanently' again, and the "
                        "confirmation value 'DELETE' must be set.")
                for tid in ids:
                    cur = conn.execute("DELETE FROM task WHERE id = ?", (tid,))
                    n += cur.rowcount
            else:
                conn.close()
                return redirect_with("/tasks", "Unknown bulk action.")
        conn.close()
        return redirect_with("/tasks", f"{n} task(s) updated.")

    # ---------------- Task detail ----------------

    @app.get("/task/{task_id}", response_class=HTMLResponse)
    def task_detail(request: Request, task_id: str):
        conn = connect(app.state.db_path)
        task = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            conn.close()
            raise HTTPException(404, "Task not found — it may have been deleted.")
        task = dict(task)
        checklists = [dict(r) for r in conn.execute(
            "SELECT * FROM checklist_item WHERE task_id = ? ORDER BY sort_order, id", (task_id,)).fetchall()]
        comments = [dict(r) for r in conn.execute(
            "SELECT * FROM comment WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()]
        tag_rows = [dict(r) for r in conn.execute(
            "SELECT t.* FROM tag t JOIN task_tag tt ON tt.tag_id = t.id "
            "WHERE tt.task_id = ? ORDER BY t.name", (task_id,)).fetchall()]
        all_tags = [dict(r) for r in conn.execute("SELECT * FROM tag ORDER BY name").fetchall()]
        reg = get_registry(app.state.db_path)
        people = reg["people"]
        projects_list = reg["projects"]
        owners, projects, sbu_names = task_meta(conn)
        conn.close()
        return render(request, "task_detail.html", {
            "task": task, "checklists": checklists, "comments": comments,
            "tags": tag_rows, "all_tags": all_tags, "people": people,
            "projects_list": projects_list, "owners": owners, "projects": projects,
            "sbu_names": sbu_names, "today": today().isoformat(),
        }, "task-detail")

    @app.post("/api/tasks/{task_id}/edit")
    def edit_task_form(task_id: str, title: str = Form(""), description: str = Form(""),
                       status: str = Form(...), priority: str = Form("None"),
                       owner_name: str = Form(""), project_key: str = Form(...),
                       due_date: str = Form(""), start_date: str = Form("")):
        conn = connect(app.state.db_path)
        task = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            conn.close()
            raise HTTPException(404, "Task not found")
        back = "/task/" + task_id
        if status not in STATUSES:
            conn.close()
            return redirect_with(back, f"Invalid status. Use one of: {', '.join(STATUSES)}")
        if priority not in PRIORITIES:
            conn.close()
            return redirect_with(back, "Invalid priority.")
        sbu_code, project_code = project_key.split("|", 1) if "|" in project_key else (None, None)
        if not sbu_code or conn.execute(
                "SELECT 1 FROM project WHERE sbu_code = ? AND code = ?",
                (sbu_code, project_code)).fetchone() is None:
            conn.close()
            return redirect_with(back, "Project not found — add it in Registries first.")
        owner = None
        if owner_name.strip():
            row = conn.execute(
                "SELECT id FROM person WHERE lower(name) = lower(?)",
                (owner_name.strip(),)).fetchone()
            owner = row["id"] if row else insert_person_get_id(conn, owner_name.strip())
        for field, val in [("due_date", due_date), ("start_date", start_date)]:
            if val.strip():
                try:
                    date.fromisoformat(val)
                except ValueError:
                    conn.close()
                    return redirect_with(back, f"{field} must be in YYYY-MM-DD format.")
        completed = None
        if status == "Completed" and task["status"] != "Completed":
            completed = now_iso()
        with conn:
            conn.execute(
                "UPDATE task SET title = ?, description = ?, status = ?, priority = ?, "
                "owner_person_id = ?, sbu_code = ?, project_code = ?, due_date = ?, "
                "start_date = ?, completed_at = COALESCE(?, completed_at), updated_at = ? "
                "WHERE id = ?",
                (title, description, status, priority, owner, sbu_code, project_code,
                 due_date or None, start_date or None, completed, now_iso(), task_id))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with(back, "Task saved.")

    @app.post("/api/tasks/{task_id}/checklist")
    def add_checklist(task_id: str, title: str = Form(...)):
        conn = connect(app.state.db_path)
        if conn.execute("SELECT 1 FROM task WHERE id = ?", (task_id,)).fetchone() is None:
            conn.close()
            return redirect_with("/tasks", "Task not found — it may have been deleted.")
        n = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) m FROM checklist_item WHERE task_id = ?",
            (task_id,)).fetchone()["m"]
        with conn:
            conn.execute(
                "INSERT INTO checklist_item (task_id, title, is_completed, sort_order) "
                "VALUES (?, ?, 0, ?)", (task_id, title, n + 1))
        conn.close()
        return redirect_with("/task/" + task_id, "Checklist item added.")

    @app.post("/api/checklist/{item_id}/toggle")
    def toggle_checklist(item_id: int):
        conn = connect(app.state.db_path)
        row = conn.execute(
            "SELECT * FROM checklist_item WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(404, "Checklist item not found")
        with conn:
            conn.execute(
                "UPDATE checklist_item SET is_completed = ? WHERE id = ?",
                (0 if row["is_completed"] else 1, item_id))
        conn.close()
        return redirect_with("/task/" + row["task_id"], "Checklist updated.")

    @app.post("/api/checklist/{item_id}/delete")
    def delete_checklist(item_id: int):
        conn = connect(app.state.db_path)
        row = conn.execute(
            "SELECT task_id FROM checklist_item WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(404, "Checklist item not found")
        with conn:
            conn.execute("DELETE FROM checklist_item WHERE id = ?", (item_id,))
        conn.close()
        return redirect_with("/task/" + row["task_id"], "Checklist item removed.")

    @app.post("/api/tasks/{task_id}/comments")
    def add_comment(task_id: str, body: str = Form(...)):
        conn = connect(app.state.db_path)
        if conn.execute("SELECT 1 FROM task WHERE id = ?", (task_id,)).fetchone() is None:
            conn.close()
            return redirect_with("/tasks", "Task not found — it may have been deleted.")
        with conn:
            conn.execute(
                "INSERT INTO comment (task_id, body, created_at) VALUES (?, ?, ?)",
                (task_id, body, now_iso()))
        conn.close()
        return redirect_with("/task/" + task_id, "Comment added.")

    @app.post("/api/tasks/{task_id}/tags")
    def add_tag(task_id: str, name: str = Form(...), color: str = Form("#7C5CD6")):
        conn = connect(app.state.db_path)
        if conn.execute("SELECT 1 FROM task WHERE id = ?", (task_id,)).fetchone() is None:
            conn.close()
            return redirect_with("/tasks", "Task not found — it may have been deleted.")
        name = name.strip()
        if not name:
            conn.close()
            return redirect_with("/task/" + task_id, "Tag needs a name.")
        row = conn.execute("SELECT id FROM tag WHERE lower(name) = lower(?)", (name,)).fetchone()
        with conn:
            if row is None:
                if getattr(conn, "backend", "") == "pg":
                    cur = conn.execute(
                        "INSERT INTO tag (name, color) VALUES (?, ?) RETURNING id",
                        (name, color))
                    tag_id = cur.fetchone()["id"]
                else:
                    cur = conn.execute(
                        "INSERT INTO tag (name, color) VALUES (?, ?)", (name, color))
                    tag_id = cur.lastrowid
            else:
                tag_id = row["id"]
            conn.execute(
                "INSERT INTO task_tag (task_id, tag_id) VALUES (?, ?) "
                "ON CONFLICT DO NOTHING", (task_id, tag_id))
        conn.close()
        return redirect_with("/task/" + task_id, f"Tag '{name}' added.")

    @app.post("/api/tasks/{task_id}/tags/{tag_id}/remove")
    def remove_tag(task_id: str, tag_id: int):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "DELETE FROM task_tag WHERE task_id = ? AND tag_id = ?", (task_id, tag_id))
        conn.close()
        return redirect_with("/task/" + task_id, "Tag removed.")

    @app.post("/api/tasks/{task_id}/duplicate")
    def duplicate_task(task_id: str):
        conn = connect(app.state.db_path)
        task = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            conn.close()
            raise HTTPException(404, "Task not found")
        new_id = create_task(conn, task["sbu_code"], task["project_code"],
                             f"{task['title']} (copy)", task["description"])
        with conn:
            conn.execute(
                "UPDATE task SET priority = ?, owner_person_id = ?, due_date = ?, "
                "start_date = ? WHERE id = ?",
                (task["priority"], task["owner_person_id"], task["due_date"],
                 task["start_date"], new_id))
        conn.close()
        return redirect_with("/task/" + new_id, f"Duplicated as {new_id}.")

    @app.post("/api/tasks/{task_id}/archive")
    def archive_task(task_id: str):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "UPDATE task SET archived_at = ? WHERE id = ?", (now_iso(), task_id))
        conn.close()
        return redirect_with("/tasks", f"{task_id} archived.")

    @app.post("/api/tasks/{task_id}/restore")
    def restore_task(task_id: str):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "UPDATE task SET archived_at = NULL WHERE id = ?", (task_id,))
        conn.close()
        return redirect_with("/task/" + task_id, f"{task_id} restored.")

    # ---------------- SBU Kanban ----------------

    @app.get("/sbu/{sbu_code}", response_class=HTMLResponse)
    def kanban(request: Request, sbu_code: str):
        conn = connect(app.state.db_path)
        sbu = conn.execute("SELECT * FROM sbu WHERE code = ?", (sbu_code,)).fetchone()
        if sbu is None:
            conn.close()
            raise HTTPException(404, "Unknown SBU. Add it in Registries first.")
        proj_f = request.query_params.get("project", "").strip()
        own_f = request.query_params.get("owner", "").strip()

        q = "SELECT * FROM task WHERE sbu_code = ? AND archived_at IS NULL"
        args = [sbu_code]
        if proj_f:
            q += " AND project_code = ?"
            args.append(proj_f)
        if own_f:
            q += " AND owner_person_id = ?"
            args.append(int(own_f))
        q += " ORDER BY due_date IS NULL, due_date, id"
        tasks = [dict(r) for r in conn.execute(q, args).fetchall()]

        reg = get_registry(app.state.db_path)
        projects = [p for p in reg["projects"] if p["sbu_code"] == sbu_code]
        people = reg["people"]
        conn.close()

        columns = {s: [t for t in tasks if t["status"] == s] for s in STATUSES}
        owners = {p["id"]: p["name"] for p in people}
        return render(request, "kanban.html", {
            "sbu": dict(sbu), "columns": columns, "projects": projects,
            "people": people, "owners": owners,
            "proj_f": proj_f, "own_f": own_f, "today": today().isoformat(),
        }, "kanban", current_sbu=sbu_code)

    # ---------------- Task API ----------------

    @app.post("/api/quick-add")
    def quick_add(title: str = Form(...), project_key: str = Form(...)):
        if "|" not in project_key:
            return redirect_with("/tasks", "Pick a project for the new task.")
        sbu_code, project_code = project_key.split("|", 1)
        conn = connect(app.state.db_path)
        proj = conn.execute(
            "SELECT 1 FROM project WHERE sbu_code = ? AND code = ?",
            (sbu_code, project_code)).fetchone()
        if proj is None:
            conn.close()
            return redirect_with("/tasks", "Project not found — add it in Registries first.")
        task_id = create_task(conn, sbu_code, project_code, title.strip())
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/task/" + task_id, f"Task {task_id} created.")

    @app.post("/api/tasks/{task_id}/delete")
    def delete_task_form(task_id: str, confirm: str = Form("")):
        if confirm.strip() != task_id:
            return redirect_with(
                "/task/" + task_id,
                f"Type {task_id} in the confirmation box to delete this task.")
        conn = connect(app.state.db_path)
        with conn:
            cur = conn.execute("DELETE FROM task WHERE id = ?", (task_id,))
        conn.close()
        if cur.rowcount == 0:
            raise HTTPException(404, "Task not found")
        return redirect_with("/tasks", f"{task_id} deleted permanently.")

    @app.post("/api/tasks")
    def add_task(sbu_code: str = Form(...), project_code: str = Form(...),
                 title: str = Form(""), description: str = Form(""),
                 owner_name: str = Form(""), due_date: str = Form("")):
        conn = connect(app.state.db_path)
        back = "/sbu/" + sbu_code
        proj = conn.execute(
            "SELECT * FROM project WHERE sbu_code = ? AND code = ?",
            (sbu_code, project_code)).fetchone()
        if proj is None:
            conn.close()
            return redirect_with(back, f"Project {sbu_code}-{project_code} not found — add it in Registries first.")
        owner = None
        if owner_name.strip():
            name = owner_name.strip()
            row = conn.execute(
                "SELECT id FROM person WHERE lower(name) = lower(?)", (name,)).fetchone()
            if row:
                owner = row["id"]
            else:
                owner = insert_person_get_id(conn, name)
        if due_date.strip():
            try:
                date.fromisoformat(due_date)
            except ValueError:
                conn.close()
                return redirect_with(back, "Due date must be in YYYY-MM-DD format.")
        else:
            due_date = None
        task_id = create_task(conn, sbu_code, project_code, title, description)
        with conn:
            conn.execute(
                "UPDATE task SET owner_person_id = ?, due_date = ? WHERE id = ?",
                (owner, due_date, task_id))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with(back, f"Task {task_id} added.")

    class TaskPatch(BaseModel):
        status: str | None = None
        title: str | None = None
        description: str | None = None
        due_date: str | None = None
        owner_person_id: int | None = None

    @app.patch("/api/tasks/{task_id}")
    def patch_task(task_id: str, patch: TaskPatch):
        conn = connect(app.state.db_path)
        task = conn.execute("SELECT * FROM task WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            conn.close()
            raise HTTPException(404, "Task not found")
        updates, values = [], []
        if patch.status is not None:
            if patch.status not in STATUSES:
                conn.close()
                raise HTTPException(400, f"Invalid status. Use one of: {', '.join(STATUSES)}")
            updates.append("status = ?")
            values.append(patch.status)
            if patch.status == "Completed":
                updates.append("completed_at = ?")
                values.append(now_iso())
            elif task["status"] == "Completed":
                updates.append("completed_at = NULL")
        if patch.title is not None:
            updates.append("title = ?")
            values.append(patch.title)
        if patch.description is not None:
            updates.append("description = ?")
            values.append(patch.description)
        if patch.due_date is not None:
            if patch.due_date.strip():
                try:
                    date.fromisoformat(patch.due_date)
                except ValueError:
                    conn.close()
                    raise HTTPException(400, "Due date must be in YYYY-MM-DD format.")
                updates.append("due_date = ?")
                values.append(patch.due_date)
            else:
                updates.append("due_date = NULL")
        if patch.owner_person_id is not None:
            updates.append("owner_person_id = ?")
            values.append(patch.owner_person_id)
        if updates:
            updates.append("updated_at = ?")
            values.append(now_iso())
            values.append(task_id)
            with conn:
                conn.execute(f"UPDATE task SET {', '.join(updates)} WHERE id = ?", values)
        updated = dict(conn.execute(
            "SELECT * FROM task WHERE id = ?", (task_id,)).fetchone())
        conn.close()
        return JSONResponse(updated)

    @app.delete("/api/tasks/{task_id}")
    def delete_task(task_id: str):
        conn = connect(app.state.db_path)
        with conn:
            cur = conn.execute("DELETE FROM task WHERE id = ?", (task_id,))
        conn.close()
        if cur.rowcount == 0:
            raise HTTPException(404, "Task not found")
        return JSONResponse({"ok": True})

    # ---------------- Registries ----------------

    @app.get("/registries", response_class=HTMLResponse)
    def registries(request: Request):
        conn = connect(app.state.db_path)
        sbus = [dict(r) for r in conn.execute(
            "SELECT s.*, p.name AS lead_name FROM sbu s "
            "LEFT JOIN person p ON p.id = s.lead_person_id ORDER BY s.code").fetchall()]
        projects = [dict(r) for r in conn.execute(
            "SELECT pr.*, p.name AS owner_name FROM project pr "
            "LEFT JOIN person p ON p.id = pr.owner_person_id "
            "ORDER BY pr.sbu_code, pr.code").fetchall()]
        people = [dict(r) for r in conn.execute(
            "SELECT * FROM person ORDER BY name").fetchall()]
        counters = [dict(r) for r in conn.execute(
            "SELECT * FROM task_counter ORDER BY sbu_code, project_code").fetchall()]
        conn.close()
        return render(request, "registries.html", {
            "sbus": sbus, "projects": projects, "people": people, "counters": counters,
        }, "registries")

    @app.post("/api/sbu")
    def add_sbu(code: str = Form(...), company_name: str = Form("")):
        conn = connect(app.state.db_path)
        code = code.strip().upper()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO sbu (code, company_name, status) VALUES (?, ?, 'Active')",
                    (code, company_name))
        except sqlite3.IntegrityError:
            conn.close()
            return redirect_with("/registries", f"SBU code {code} already exists.")
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"SBU {code} added — its board is now in the sidebar.")

    @app.post("/api/sbu/{code}/edit")
    def edit_sbu(code: str, company_name: str = Form(""),
                 lead_person_id: str = Form(""), status: str = Form("Active")):
        conn = connect(app.state.db_path)
        lead = int(lead_person_id) if lead_person_id.strip() else None
        with conn:
            conn.execute(
                "UPDATE sbu SET company_name = ?, lead_person_id = ?, status = ? WHERE code = ?",
                (company_name, lead, status, code))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"SBU {code} updated.")

    @app.post("/api/project")
    def add_project(sbu_code: str = Form(...), code: str = Form(""),
                    project_code: str = Form(""), name: str = Form("")):
        conn = connect(app.state.db_path)
        code = (code or project_code).strip().upper()
        if not code:
            conn.close()
            return redirect_with("/registries", "Project needs a code (letters and numbers).")
        try:
            with conn:
                conn.execute(
                    "INSERT INTO project (sbu_code, code, name, status) VALUES (?, ?, ?, 'Active')",
                    (sbu_code, code, name))
        except sqlite3.IntegrityError:
            conn.close()
            return redirect_with("/registries", f"Project {sbu_code}-{code} already exists (or SBU {sbu_code} does not exist).")
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"Project {sbu_code}-{code} added.")

    @app.post("/api/project/{sbu_code}/{code}/edit")
    def edit_project(sbu_code: str, code: str, name: str = Form(""),
                     owner_person_id: str = Form(""), status: str = Form("Active")):
        conn = connect(app.state.db_path)
        owner = int(owner_person_id) if owner_person_id.strip() else None
        with conn:
            conn.execute(
                "UPDATE project SET name = ?, owner_person_id = ?, status = ? "
                "WHERE sbu_code = ? AND code = ?",
                (name, owner, status, sbu_code, code))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"Project {sbu_code}-{code} updated.")

    @app.post("/api/project/{sbu_code}/{code}/delete")
    def delete_project(sbu_code: str, code: str):
        conn = connect(app.state.db_path)
        n = conn.execute(
            "SELECT COUNT(*) c FROM task WHERE sbu_code = ? AND project_code = ?",
            (sbu_code, code)).fetchone()["c"]
        if n:
            conn.close()
            return redirect_with(
                "/registries",
                f"Project {sbu_code}-{code} has {n} task(s), so it can't be deleted. "
                "Archive it instead (Edit → Status = Archived) — tasks keep their IDs.")
        with conn:
            conn.execute(
                "DELETE FROM task_counter WHERE sbu_code = ? AND project_code = ?",
                (sbu_code, code))
            conn.execute(
                "DELETE FROM project WHERE sbu_code = ? AND code = ?",
                (sbu_code, code))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"Project {sbu_code}-{code} deleted.")

    @app.post("/api/person")
    def add_person(name: str = Form(...), role: str = Form(""),
                   sbu_code: str = Form(""), contact: str = Form("")):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "INSERT INTO person (name, role, sbu_code, contact) VALUES (?, ?, ?, ?)",
                (name, role, sbu_code or None, contact))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"Person {name} added.")

    @app.post("/api/person/{person_id}/edit")
    def edit_person(person_id: int, name: str = Form(...), role: str = Form(""),
                    sbu_code: str = Form(""), contact: str = Form("")):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "UPDATE person SET name = ?, role = ?, sbu_code = ?, contact = ? WHERE id = ?",
                (name, role, sbu_code or None, contact, person_id))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with("/registries", f"Person {name} updated.")

    # ---------------- Waiting on Others ----------------

    @app.get("/waiting", response_class=HTMLResponse)
    def waiting(request: Request):
        conn = connect(app.state.db_path)
        rows = [dict(r) for r in conn.execute(
            "SELECT w.*, t.title AS task_title, t.sbu_code, t.project_code, p.name AS person_name "
            "FROM waiting_on w "
            "JOIN task t ON t.id = w.task_id "
            "JOIN person p ON p.id = w.person_id "
            "WHERE w.resolved_at IS NULL "
            "ORDER BY w.chase_date IS NULL, w.chase_date, w.id").fetchall()]
        tasks = [dict(r) for r in conn.execute(
            "SELECT id, title FROM task WHERE archived_at IS NULL ORDER BY id").fetchall()]
        people = get_registry(app.state.db_path)["people"]
        projects = get_registry(app.state.db_path)["projects"]
        conn.close()
        return render(request, "waiting.html", {
            "rows": rows, "tasks": tasks, "people": people, "projects": projects,
            "today": today().isoformat(),
        }, "waiting")

    @app.post("/api/waiting")
    def add_waiting(task_text: str = Form(...), project_key: str = Form(""),
                    person_name: str = Form(...), asked_date: str = Form(""),
                    chase_date: str = Form("")):
        conn = connect(app.state.db_path)
        task_text = task_text.strip()
        row = conn.execute(
            "SELECT id FROM task WHERE id = ?", (task_text,)).fetchone()
        if row is None:
            if not project_key or "|" not in project_key:
                conn.close()
                return redirect_with("/waiting",
                                     "That task ID doesn't exist yet — pick a project below to create it as a new Pending task.")
            sbu_code, project_code = project_key.split("|", 1)
            proj = conn.execute(
                "SELECT * FROM project WHERE sbu_code = ? AND code = ?",
                (sbu_code, project_code)).fetchone()
            if proj is None:
                conn.close()
                return redirect_with("/waiting", "Project not found — add it in Registries first.")
            task_id = create_task(conn, sbu_code, project_code, task_text)
        else:
            task_id = task_text
        name = person_name.strip()
        if not name:
            conn.close()
            return redirect_with("/waiting", "Write the name of the person you are waiting on.")
        person = conn.execute(
            "SELECT id FROM person WHERE lower(name) = lower(?)", (name,)).fetchone()
        if person:
            person_id = person["id"]
        else:
            person_id = insert_person_get_id(conn, name)
        with conn:
            conn.execute(
                "INSERT INTO waiting_on (task_id, person_id, asked_date, chase_date) "
                "VALUES (?, ?, ?, ?)",
                (task_id, person_id, asked_date or None, chase_date or None))
        conn.close()
        bust_registry(app.state.db_path)
        return redirect_with(
            "/waiting",
            f"Now waiting on {name} for {task_id} — chase by {chase_date or '—'}.")

    @app.post("/api/waiting/{waiting_id}/resolve")
    def resolve_waiting(waiting_id: int):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "UPDATE waiting_on SET resolved_at = ? WHERE id = ?",
                (now_iso(), waiting_id))
        conn.close()
        return redirect_with("/waiting", "Marked as resolved.")

    # ---------------- Ideas & Backlog ----------------

    @app.get("/ideas", response_class=HTMLResponse)
    def ideas(request: Request):
        conn = connect(app.state.db_path)
        idea_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM idea ORDER BY promoted_task_id IS NOT NULL, created_at DESC, id DESC").fetchall()]
        reg = get_registry(app.state.db_path)
        sbus = reg["sbus"]
        projects = reg["projects"]
        conn.close()
        return render(request, "ideas.html", {
            "ideas": idea_rows, "sbus": sbus, "projects": projects,
        }, "ideas")

    @app.post("/api/ideas")
    def add_idea(title: str = Form(""), note: str = Form(""), sbu_code: str = Form("")):
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "INSERT INTO idea (title, note, sbu_code, created_at) VALUES (?, ?, ?, ?)",
                (title, note, sbu_code or None, now_iso()))
        conn.close()
        return redirect_with("/ideas", "Idea added to the backlog.")

    @app.post("/api/ideas/{idea_id}/promote")
    def promote_idea(idea_id: int, sbu_code: str = Form(...), project_code: str = Form(...)):
        conn = connect(app.state.db_path)
        idea = conn.execute("SELECT * FROM idea WHERE id = ?", (idea_id,)).fetchone()
        if idea is None or idea["promoted_task_id"]:
            conn.close()
            return redirect_with("/ideas", "This idea is already promoted or does not exist.")
        proj = conn.execute(
            "SELECT * FROM project WHERE sbu_code = ? AND code = ?",
            (sbu_code, project_code)).fetchone()
        if proj is None:
            conn.close()
            return redirect_with("/ideas", f"Project {sbu_code}-{project_code} not found — add it in Registries first.")
        task_id = create_task(conn, sbu_code, project_code, idea["title"], idea["note"])
        with conn:
            conn.execute(
                "UPDATE idea SET promoted_task_id = ? WHERE id = ?", (task_id, idea_id))
        conn.close()
        return redirect_with("/ideas", f"Idea promoted to task {task_id}.")

    # ---------------- Weekly Review ----------------

    def prefill_lines(conn):
        done = conn.execute(
            "SELECT id, title FROM task WHERE status = 'Completed' AND archived_at IS NULL "
            "ORDER BY completed_at").fetchall()
        slipped = conn.execute(
            "SELECT id, title, due_date FROM task "
            "WHERE archived_at IS NULL AND status != 'Completed' "
            "AND due_date IS NOT NULL AND due_date < ? ORDER BY due_date",
            (today().isoformat(),)).fetchall()
        done_text = "\n".join(f"{r['id']} {r['title'] or '(no title)'}" for r in done)
        slipped_text = "\n".join(
            f"{r['id']} {r['title'] or '(no title)'} (due {r['due_date']})" for r in slipped)
        return done_text, slipped_text

    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request):
        conn = connect(app.state.db_path)
        week = current_monday().isoformat()
        entry = conn.execute(
            "SELECT * FROM weekly_review WHERE week_start = ?", (week,)).fetchone()
        prefilled = False
        if entry is None:
            prefilled = True
            done_text, slipped_text = prefill_lines(conn)
            entry = {"done": done_text, "slipped": slipped_text,
                     "decisions": "", "next_priorities": ""}
        else:
            entry = dict(entry)
        conn.close()
        return render(request, "review.html", {
            "week": week, "entry": entry, "prefilled": prefilled,
        }, "review")

    @app.post("/api/review/finish")
    def finish_review(done: str = Form(""), slipped: str = Form(""),
                      decisions: str = Form(""), next_priorities: str = Form("")):
        week = current_monday().isoformat()
        conn = connect(app.state.db_path)
        with conn:
            conn.execute(
                "INSERT INTO weekly_review (week_start, done, slipped, decisions, next_priorities) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(week_start) DO UPDATE SET "
                "done = excluded.done, slipped = excluded.slipped, "
                "decisions = excluded.decisions, next_priorities = excluded.next_priorities",
                (week, done, slipped, decisions, next_priorities))
            cur = conn.execute(
                "UPDATE task SET archived_at = ? "
                "WHERE status = 'Completed' AND archived_at IS NULL", (now_iso(),))
        conn.close()
        return redirect_with(
            "/review",
            f"Review saved for the week of {week}. {cur.rowcount} completed task(s) moved to Archive.")

    # ---------------- Archive ----------------

    @app.get("/archive", response_class=HTMLResponse)
    def archive(request: Request):
        q = request.query_params.get("q", "").strip()
        conn = connect(app.state.db_path)
        sql = "SELECT * FROM task WHERE archived_at IS NOT NULL"
        args = []
        if q:
            sql += " AND id LIKE ?"
            args.append(f"%{q}%")
        sql += " ORDER BY completed_at DESC, id"
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        owners = {r["id"]: r["name"] for r in conn.execute(
            "SELECT id, name FROM person").fetchall()}
        conn.close()
        return render(request, "archive.html", {
            "groups": group_by_month(rows), "month_label": month_label,
            "owners": owners, "q": q,
        }, "archive")

    return app


app = create_app()
