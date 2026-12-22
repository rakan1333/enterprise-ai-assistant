"""الورديات: الدوام المتوقع لكل موظف، والتأخير والخروج المبكر بالنسبة له.

الأوقات في الجدول محلية (HH:MM) بتوقيت APP_TZ، وسجلات الحضور UTC.
التحويل يحدث هنا فقط. وردية تنتهي بعد منتصف الليل (end < start)
تُحسب نهايتها في اليوم التالي، واليوم يُنسب لبدايتها.

الأيام أرقام: 0 الأحد … 6 السبت. الافتراضي "01234" (الأحد–الخميس).
الإدارة للمسؤول وحده — يُفرض في api.py.
"""

import os
import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import tools

LOCAL_TZ = ZoneInfo(os.getenv("APP_TZ", "Asia/Riyadh"))
DEFAULT_DAY_MINUTES = 8 * 60
ACCEPTED_IN = ("inside", "manually_added")

DAY_NAMES = ("الأحد", "الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class ShiftError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _db(path) -> Path:
    return Path(path) if path else tools.DB_PATH


def _conn(path):
    c = sqlite3.connect(_db(path), timeout=10)
    c.row_factory = sqlite3.Row
    return c


# ---------- التحقق ----------

def _clean(name, start_time, end_time, days, grace_minutes) -> tuple:
    name = (name or "").strip()
    if not 2 <= len(name) <= 40:
        raise ShiftError("اسم الوردية من 2 إلى 40 حرفاً")
    for label, t in (("البداية", start_time), ("النهاية", end_time)):
        if not _TIME_RE.match(t or ""):
            raise ShiftError(f"وقت {label} بصيغة HH:MM")
    if start_time == end_time:
        raise ShiftError("البداية والنهاية متساويتان")
    days = "".join(sorted(set(days or "")))
    if not days or any(d not in "0123456" for d in days):
        raise ShiftError("اختر يوماً واحداً على الأقل")
    if not isinstance(grace_minutes, int) or not 0 <= grace_minutes <= 120:
        raise ShiftError("مهلة التأخير بين 0 و 120 دقيقة")
    return name, start_time, end_time, days, grace_minutes


def _t(hhmm: str) -> time:
    h, m = hhmm.split(":")
    return time(int(h), int(m))


def duration_minutes(shift: dict) -> int:
    s = _t(shift["start_time"]); e = _t(shift["end_time"])
    start = s.hour * 60 + s.minute
    end = e.hour * 60 + e.minute
    return end - start if end > start else end + 24 * 60 - start


def weekday_digit(d: date) -> str:
    return str(d.isoweekday() % 7)     # الأحد = 0


def works_on(shift: dict, d: date) -> bool:
    return weekday_digit(d) in shift["days"]


def window(shift: dict, d: date) -> tuple[datetime, datetime]:
    """بداية الوردية ونهايتها ليوم d، بتوقيت UTC."""
    start = datetime.combine(d, _t(shift["start_time"]), LOCAL_TZ)
    end = start + timedelta(minutes=duration_minutes(shift))
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def describe(shift: dict | None) -> dict | None:
    if not shift:
        return None
    out = dict(shift)
    out["minutes"] = duration_minutes(shift)
    out["days_label"] = "، ".join(DAY_NAMES[int(d)] for d in shift["days"])
    return out


# ---------- الإدارة ----------

def list_shifts(path=None) -> list[dict]:
    c = _conn(path)
    try:
        rows = [dict(r) for r in c.execute(
            """SELECT s.*, (SELECT COUNT(*) FROM employees e WHERE e.shift_id = s.shift_id
                             AND COALESCE(e.employment_status,'active') = 'active') AS members
                 FROM shifts s ORDER BY s.is_active DESC, s.start_time, s.name""")]
    finally:
        c.close()
    return [describe(r) for r in rows]


def get(shift_id: int, path=None) -> dict | None:
    c = _conn(path)
    try:
        r = c.execute("SELECT * FROM shifts WHERE shift_id = ?", (shift_id,)).fetchone()
    finally:
        c.close()
    return dict(r) if r else None


def create(name, start_time, end_time, days="01234", grace_minutes=15, path=None) -> dict:
    vals = _clean(name, start_time, end_time, days, grace_minutes)
    c = _conn(path)
    try:
        with c:
            cur = c.execute(
                """INSERT INTO shifts (name, start_time, end_time, days, grace_minutes,
                                       is_active, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)""",
                (*vals, datetime.now(timezone.utc).isoformat(timespec="seconds")))
    except sqlite3.IntegrityError:
        raise ShiftError("يوجد وردية بهذا الاسم", 409)
    finally:
        c.close()
    return describe(get(cur.lastrowid, path))


def update(shift_id: int, path=None, **fields) -> dict:
    cur = get(shift_id, path)
    if not cur:
        raise ShiftError("الوردية غير موجودة", 404)
    merged = {**cur, **{k: v for k, v in fields.items() if v is not None}}
    vals = _clean(merged["name"], merged["start_time"], merged["end_time"],
                  merged["days"], merged["grace_minutes"])
    active = 1 if merged.get("is_active") in (1, True) else 0
    c = _conn(path)
    try:
        with c:
            c.execute(
                """UPDATE shifts SET name=?, start_time=?, end_time=?, days=?,
                                     grace_minutes=?, is_active=? WHERE shift_id=?""",
                (*vals, active, shift_id))
    except sqlite3.IntegrityError:
        raise ShiftError("يوجد وردية بهذا الاسم", 409)
    finally:
        c.close()
    return describe(get(shift_id, path))


def assign(employee_id: str, shift_id: int | None, path=None) -> dict:
    c = _conn(path)
    try:
        with c:
            emp = c.execute("SELECT name FROM employees WHERE employee_id = ?",
                            (employee_id,)).fetchone()
            if not emp:
                raise ShiftError("الموظف غير موجود", 404)
            if shift_id is not None:
                s = c.execute("SELECT is_active FROM shifts WHERE shift_id = ?",
                              (shift_id,)).fetchone()
                if not s:
                    raise ShiftError("الوردية غير موجودة", 404)
                if not s["is_active"]:
                    raise ShiftError("الوردية موقوفة")
            c.execute("UPDATE employees SET shift_id = ? WHERE employee_id = ?",
                      (shift_id, employee_id))
    finally:
        c.close()
    return {"employee_id": employee_id, "name": emp["name"], "shift_id": shift_id}


def shift_for(employee_id: str, path=None) -> dict | None:
    """وردية الموظف الفعّالة. الموقوفة تُعامل كأن لا وردية."""
    c = _conn(path)
    try:
        r = c.execute(
            """SELECT s.* FROM employees e JOIN shifts s ON s.shift_id = e.shift_id
                WHERE e.employee_id = ? AND s.is_active = 1""",
            (employee_id,)).fetchone()
    finally:
        c.close()
    return describe(dict(r)) if r else None


def shifts_for(employee_ids, path=None) -> dict:
    ids = [e for e in (employee_ids or []) if e]
    if not ids:
        return {}
    c = _conn(path)
    try:
        rows = c.execute(
            f"""SELECT e.employee_id, s.* FROM employees e JOIN shifts s ON s.shift_id = e.shift_id
                 WHERE s.is_active = 1 AND e.employee_id IN ({",".join("?" * len(ids))})""",
            ids).fetchall()
    finally:
        c.close()
    out = {}
    for r in rows:
        d = dict(r); emp = d.pop("employee_id")
        out[emp] = describe(d)
    return out


# ---------- الحساب ----------

def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    d = datetime.fromisoformat(ts)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def local_day(ts: str) -> date:
    return _parse(ts).astimezone(LOCAL_TZ).date()


def is_session(r: dict) -> bool:
    return r.get("in_verdict") in ACCEPTED_IN


def day_status(records: list[dict], shift: dict | None, d: date) -> dict:
    """ملخّص يوم واحد لموظف واحد. records: سجلاته التي بدأت في هذا اليوم محلياً."""
    sessions = sorted((r for r in records if is_session(r)), key=lambda r: r["check_in_at"])
    worked = 0
    for r in sessions:
        a, b = _parse(r["check_in_at"]), _parse(r.get("check_out_at"))
        if b and r.get("out_verdict") != "conflict_closed":
            worked += max(0, int((b - a).total_seconds() // 60))
    out = {
        "date": d.isoformat(),
        "weekday": DAY_NAMES[int(weekday_digit(d))],
        "sessions": len(sessions),
        "rejected_attempts": sum(1 for r in records if not is_session(r)),
        "first_in": sessions[0]["check_in_at"] if sessions else None,
        "last_out": None,
        "worked_minutes": worked,
        "scheduled": bool(shift and works_on(shift, d)),
        "expected_minutes": 0,
        "late_minutes": 0,
        "early_leave_minutes": 0,
        "absent": False,
    }
    closed = [r for r in sessions if r.get("check_out_at")]
    if closed:
        out["last_out"] = max(r["check_out_at"] for r in closed)

    if not out["scheduled"]:
        return out
    start, end = window(shift, d)
    out["expected_minutes"] = duration_minutes(shift)
    if not sessions:
        out["absent"] = True
        return out
    first = _parse(sessions[0]["check_in_at"])
    late = int((first - start).total_seconds() // 60)
    if late > shift["grace_minutes"]:
        out["late_minutes"] = late
    still_open = any(not r.get("check_out_at") for r in sessions)
    if out["last_out"] and not still_open:
        early = int((end - _parse(out["last_out"])).total_seconds() // 60)
        if early > 0:
            out["early_leave_minutes"] = early
    return out


def group_by_day(records: list[dict]) -> dict:
    days: dict = {}
    for r in records:
        days.setdefault(local_day(r["check_in_at"]), []).append(r)
    return days


def month_bounds(month: str) -> tuple[date, date, str, str]:
    """'2026-12' → أول يوم، أول يوم في الشهر التالي، وحدّان UTC بإزاحة صريحة."""
    try:
        first = datetime.strptime(month, "%Y-%m").date().replace(day=1)
    except (ValueError, TypeError):
        raise ShiftError("الشهر بصيغة YYYY-MM")
    nxt = (first + timedelta(days=32)).replace(day=1)
    start = datetime.combine(first, time(0), LOCAL_TZ).astimezone(timezone.utc)
    end = datetime.combine(nxt, time(0), LOCAL_TZ).astimezone(timezone.utc)
    return first, nxt, start.isoformat(), end.isoformat()


def today_local() -> date:
    return datetime.now(LOCAL_TZ).date()
