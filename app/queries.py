"""Pure query helpers, shared by routes and tests."""
from datetime import date, timedelta


def is_overdue(task, today):
    """Rule 6: overdue = due_date before today and status is not Completed."""
    if not task.get("due_date"):
        return False
    try:
        due = date.fromisoformat(task["due_date"])
    except (ValueError, TypeError):
        return False
    return due < today and task.get("status") != "Completed"


def dashboard_data(conn, today):
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM task WHERE archived_at IS NULL").fetchall()]

    counts = {}
    for t in rows:
        bucket = counts.setdefault(t["sbu_code"], {})
        bucket[t["status"]] = bucket.get(t["status"], 0) + 1

    due_week, escalations, seen = [], [], set()
    totals = {}
    overdue = 0
    for t in rows:
        totals[t["status"]] = totals.get(t["status"], 0) + 1
        if is_overdue(t, today):
            overdue += 1
        if t["status"] != "Completed" and t.get("due_date"):
            try:
                d = date.fromisoformat(t["due_date"])
            except ValueError:
                d = None
            if d is not None and today <= d <= today + timedelta(days=7):
                due_week.append(t)
        if is_overdue(t, today) or t["status"] == "Blocked":
            if t["id"] not in seen:
                seen.add(t["id"])
                escalations.append(t)

    due_week.sort(key=lambda t: (t["due_date"] or "9999-99-99", t["id"]))
    escalations.sort(key=lambda t: (t["due_date"] or "9999-99-99", t["id"]))
    return {"counts": counts, "due_week": due_week, "escalations": escalations,
            "totals": totals, "overdue": overdue, "total": len(rows)}


def group_by_month(rows):
    """Group rows (dicts with completed_at) by completion month, newest first."""
    groups = {}
    for r in rows:
        key = (r.get("completed_at") or "")[:7]
        groups.setdefault(key, []).append(r)
    return dict(sorted(groups.items(), key=lambda kv: kv[0], reverse=True))


def month_label(key):
    try:
        d = date.fromisoformat(key + "-01")
        return d.strftime("%B %Y")
    except ValueError:
        return key or "Unknown month"
