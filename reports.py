"""تقرير الحضور الشهري (Excel). قراءة فقط.

النطاق يحدّده المستدعي من tools.attendance_scope: المدير شجرته،
والمسؤول المؤسسة. هذه الوحدة لا تقرّر من يرى من.

الأيام المستقبلية لا تُحسب غياباً، وأيام الإجازة المعتمدة تُعلَّم إجازة.
"""

import io
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import shifts
import tools

NOTE = ("سجل متابعة لا إثبات: الموقع يبلغ به جهاز الموظف، ولا يُعتمد عليه وحده "
        "في الرواتب أو الجزاءات.")


def _db(path) -> Path:
    return Path(path) if path else tools.DB_PATH


def _hm(minutes: int) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}" if minutes else ""


def _local_clock(ts: str | None) -> str:
    if not ts:
        return ""
    return shifts._parse(ts).astimezone(shifts.LOCAL_TZ).strftime("%H:%M")


def _employees(scope, conn) -> list[dict]:
    sql = """SELECT employee_id, name, department, job_title, hire_date FROM employees
              WHERE COALESCE(employment_status,'active') = 'active'"""
    params: list = []
    if scope is not None:
        ids = sorted(scope)
        if not ids:
            return []
        sql += " AND employee_id IN (%s)" % ",".join("?" * len(ids))
        params = ids
    sql += " ORDER BY department, name"
    return [dict(r) for r in conn.execute(sql, params)]


def _leave_days(ids, first: date, nxt: date, conn) -> dict:
    out: dict = {}
    marks = ",".join("?" * len(ids))
    for r in conn.execute(
        f"""SELECT employee_id, start_date, end_date FROM leave_requests
             WHERE status = 'approved' AND employee_id IN ({marks})
               AND start_date < ? AND end_date >= ?""",
        (*ids, nxt.isoformat(), first.isoformat())):
        try:
            a = date.fromisoformat(r["start_date"]); b = date.fromisoformat(r["end_date"])
        except ValueError:
            continue
        d = max(a, first)
        while d <= b and d < nxt:
            out.setdefault(r["employee_id"], set()).add(d)
            d += timedelta(days=1)
    return out


def build(scope, month: str, path=None) -> tuple[bytes, dict]:
    first, nxt, start_utc, end_utc = shifts.month_bounds(month)
    today = shifts.today_local()

    conn = sqlite3.connect(_db(path))
    conn.row_factory = sqlite3.Row
    try:
        emps = _employees(scope, conn)
        ids = [e["employee_id"] for e in emps]
        records: dict = {}
        leaves: dict = {}
        if ids:
            marks = ",".join("?" * len(ids))
            for r in conn.execute(
                f"""SELECT * FROM attendance_records WHERE employee_id IN ({marks})
                      AND check_in_at >= ? AND check_in_at < ? ORDER BY check_in_at""",
                (*ids, start_utc, end_utc)):
                records.setdefault(r["employee_id"], []).append(dict(r))
            leaves = _leave_days(ids, first, nxt, conn)
    finally:
        conn.close()
    shift_map = shifts.shifts_for(ids, path)

    wb = Workbook()
    summary = wb.active
    summary.title = "الملخص"
    daily = wb.create_sheet("اليومي")
    for ws in (summary, daily):
        ws.sheet_view.rightToLeft = True

    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="0E1726")
    title_font = Font(bold=True, size=14)

    def header(ws, row, cols):
        for i, h in enumerate(cols, 1):
            c = ws.cell(row=row, column=i, value=h)
            c.font = head_font; c.fill = head_fill
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    summary["A1"] = f"تقرير الحضور — {month}"; summary["A1"].font = title_font
    summary["A2"] = NOTE; summary["A2"].font = Font(italic=True, color="5D6B82")
    s_cols = ["الرقم", "الاسم", "القسم", "الوردية", "أيام الحضور", "ساعات العمل",
              "أيام التأخير", "دقائق التأخير", "خروج مبكر (أيام)", "غياب (أيام)",
              "إجازة (أيام)", "محاولات مرفوضة"]
    header(summary, 4, s_cols)

    d_cols = ["الرقم", "الاسم", "التاريخ", "اليوم", "أول حضور", "آخر انصراف",
              "الساعات", "تأخير (د)", "خروج مبكر (د)", "الحالة"]
    header(daily, 1, d_cols)

    totals = {"employees": len(emps), "present_days": 0, "late_days": 0, "absent_days": 0}
    srow, drow = 5, 2
    for e in emps:
        eid = e["employee_id"]
        shift = shift_map.get(eid)
        by_day = shifts.group_by_day(records.get(eid, []))
        on_leave = leaves.get(eid, set())
        agg = dict(present=0, worked=0, late_days=0, late_min=0, early=0,
                   absent=0, leave=0, rejected=0)
        # قبل تاريخ التعيين لا غياب: الموظف لم يكن موجوداً
        d = first
        try:
            hired = date.fromisoformat((e.get("hire_date") or "")[:10])
            d = max(first, hired)
        except ValueError:
            pass
        while d < nxt and d <= today:
            st = shifts.day_status(by_day.get(d, []), shift, d)
            status = ""
            if d in on_leave:
                status = "إجازة"; agg["leave"] += 1
            elif st["sessions"]:
                status = "حضور"; agg["present"] += 1
            elif st["absent"] and d < today:
                status = "غياب"; agg["absent"] += 1
            agg["worked"] += st["worked_minutes"]
            agg["rejected"] += st["rejected_attempts"]
            if st["late_minutes"] and d not in on_leave:
                agg["late_days"] += 1; agg["late_min"] += st["late_minutes"]
            if st["early_leave_minutes"] and d not in on_leave:
                agg["early"] += 1
            if status or st["rejected_attempts"]:
                row = [eid, e["name"], d.isoformat(), st["weekday"],
                       _local_clock(st["first_in"]), _local_clock(st["last_out"]),
                       _hm(st["worked_minutes"]), st["late_minutes"] or "",
                       st["early_leave_minutes"] or "", status or "محاولة مرفوضة"]
                for i, v in enumerate(row, 1):
                    daily.cell(row=drow, column=i, value=v)
                drow += 1
            d += timedelta(days=1)

        row = [eid, e["name"], e["department"] or "",
               (shift["name"] if shift else "بلا وردية"),
               agg["present"], _hm(agg["worked"]), agg["late_days"], agg["late_min"],
               agg["early"], agg["absent"], agg["leave"], agg["rejected"]]
        for i, v in enumerate(row, 1):
            summary.cell(row=srow, column=i, value=v)
        srow += 1
        totals["present_days"] += agg["present"]
        totals["late_days"] += agg["late_days"]
        totals["absent_days"] += agg["absent"]

    for ws, cols in ((summary, s_cols), (daily, d_cols)):
        for i, h in enumerate(cols, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(12, len(h) + 4)
        ws.column_dimensions["B"].width = 24
    summary.freeze_panes = "C5"
    daily.freeze_panes = "C2"
    summary.row_dimensions[4].height = 32

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), totals
