"""إضافة موظف حقيقي: سجل الموظف وحسابه في معاملة واحدة.

لماذا وحدة مستقلة: auth.create_user يفتح اتصالاً خاصاً ويستعمل
INSERT OR REPLACE (يستبدل حساباً قائماً بصمت). هنا نحتاج الاثنين معاً
أو لا شيء، ورفضاً صريحاً لاسم مستخدم مكرر — داخل نفس القفل.

الصلاحية (مسؤول فقط) تُفرض في api.py قبل الاستدعاء؛ هذه الوحدة لا
تثق بأي معرّف يأتي من العميل: المدير والقسم يُتحقق من وجودهما هنا.
"""

import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import auth
import seed_users

DB_PATH = Path("company.db")

# الأدوار المسموحة من نموذج الموظف. المسؤول لا يُنشأ هنا:
# واجهته إدارية بلا حضور ولا إجازات، فلا يحتاج سجل موظف.
EMPLOYEE_ROLES = ("employee", "manager")

_USERNAME_RE = re.compile(r"^[a-z0-9_.]{2,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class OnboardingError(ValueError):
    """خطأ إدخال يُعرض للمسؤول. status يحدد رمز HTTP."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _db(path) -> Path:
    return Path(path) if path else DB_PATH


def _clean(value: str | None, field: str, max_len: int, required: bool = True) -> str:
    v = (value or "").strip()
    if required and not v:
        raise OnboardingError(f"{field} مطلوب")
    if len(v) > max_len:
        raise OnboardingError(f"{field} أطول من {max_len} حرفاً")
    return v


def _next_id(conn, table: str, column: str, prefix: str) -> str:
    """التالي بعد أكبر رقم مستخدم. داخل القفل، فلا تسابق بين طلبين."""
    biggest = 0
    for (value,) in conn.execute(f"SELECT {column} FROM {table} WHERE {column} LIKE ?",
                                 (prefix + "%",)):
        tail = (value or "")[len(prefix):]
        if tail.isdigit():
            biggest = max(biggest, int(tail))
    return f"{prefix}{biggest + 1:03d}"


def create_employee(
    *,
    name: str,
    job_title: str,
    username: str,
    department_id: str = "",
    new_department: str = "",
    manager_id: str = "",
    annual_leave: int = 21,
    email: str = "",
    hire_date: str = "",
    role: str = "employee",
    password: str = "",
    shift_id: int | None = None,
    path=None,
) -> dict:
    name = _clean(name, "الاسم", 80)
    job_title = _clean(job_title, "المسمى الوظيفي", 80)
    email = _clean(email, "البريد", 120, required=False)
    if email and not _EMAIL_RE.match(email):
        raise OnboardingError("البريد غير صحيح")

    username = (username or "").strip().lower()
    if not _USERNAME_RE.match(username):
        raise OnboardingError("اسم المستخدم من 2 إلى 32 حرفاً: إنجليزية صغيرة وأرقام و _ .")

    if role not in EMPLOYEE_ROLES:
        raise OnboardingError("الدور يكون موظفاً أو مديراً")

    if not isinstance(annual_leave, int) or not 0 <= annual_leave <= 60:
        raise OnboardingError("رصيد الإجازة بين 0 و 60 يوماً")

    hire_date = (hire_date or "").strip() or date.today().isoformat()
    try:
        date.fromisoformat(hire_date)
    except ValueError:
        raise OnboardingError("تاريخ التعيين غير صحيح")

    password = (password or "").strip()
    generated = not password
    if generated:
        password = seed_users.generate_password()
    elif len(password) < 8:
        raise OnboardingError("كلمة المرور 8 محارف على الأقل")

    department_id = (department_id or "").strip()
    new_department = _clean(new_department, "اسم القسم", 60, required=False)
    if bool(department_id) == bool(new_department):
        raise OnboardingError("اختر قسماً قائماً أو اكتب اسم قسم جديد")

    manager_id = (manager_id or "").strip()
    # التجزئة بطيئة عمداً (bcrypt) — نحسبها قبل أخذ القفل
    password_hash = auth.hash_password(password)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    conn = sqlite3.connect(_db(path), isolation_level=None, timeout=10)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise OnboardingError("اسم المستخدم مستخدم بالفعل", 409)

            if new_department:
                row = conn.execute(
                    "SELECT department_id, COALESCE(is_active,1) FROM departments WHERE name = ?",
                    (new_department,),
                ).fetchone()
                if row:
                    raise OnboardingError("يوجد قسم بهذا الاسم — اختره من القائمة", 409)
                department_id = _next_id(conn, "departments", "department_id", "DEPT-")
                conn.execute(
                    """INSERT INTO departments
                       (name, headcount, transport_allowance, department_id, is_active)
                       VALUES (?, 0, 0, ?, 1)""",
                    (new_department, department_id),
                )
                department_name = new_department
            else:
                row = conn.execute(
                    "SELECT name, COALESCE(is_active,1) FROM departments WHERE department_id = ?",
                    (department_id,),
                ).fetchone()
                if not row:
                    raise OnboardingError("القسم غير موجود", 404)
                if not row[1]:
                    raise OnboardingError("القسم غير نشط")
                department_name = row[0]

            manager_name = None
            if manager_id:
                row = conn.execute(
                    """SELECT name, COALESCE(employment_status,'active')
                         FROM employees WHERE employee_id = ?""",
                    (manager_id,),
                ).fetchone()
                if not row:
                    raise OnboardingError("المدير غير موجود", 404)
                if row[1] != "active":
                    raise OnboardingError("المدير ليس على رأس العمل")
                manager_name = row[0]

            if shift_id is not None:
                row = conn.execute("SELECT is_active FROM shifts WHERE shift_id = ?",
                                   (shift_id,)).fetchone()
                if not row:
                    raise OnboardingError("الوردية غير موجودة", 404)
                if not row[0]:
                    raise OnboardingError("الوردية موقوفة")

            employee_id = _next_id(conn, "employees", "employee_id", "EMP-")
            conn.execute(
                """INSERT INTO employees
                   (employee_id, name, department, job_title, annual_leave, leave_used,
                    department_id, manager_id, email, employment_status, hire_date, created_at,
                    shift_id)
                   VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, 'active', ?, ?, ?)""",
                (employee_id, name, department_name, job_title, annual_leave,
                 department_id, manager_id or None, email or None, hire_date, now, shift_id),
            )
            conn.execute(
                """INSERT INTO users
                   (username, employee_id, employee_name, password_hash, role, created_at,
                    must_change_password)
                   VALUES (?, ?, ?, ?, ?, ?, 1)""",
                (username, employee_id, name, password_hash, role, now),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    return {
        "employee_id": employee_id,
        "name": name,
        "username": username,
        "role": role,
        "department_id": department_id,
        "department": department_name,
        "manager_id": manager_id or None,
        "manager_name": manager_name,
        "shift_id": shift_id,
        "password": password if generated else None,
    }


def list_employees(path=None) -> list[dict]:
    """للمسؤول: كل الموظفين مع الحساب المرتبط (إن وجد) واسم المدير."""
    conn = sqlite3.connect(_db(path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """SELECT e.employee_id, e.name, e.job_title, e.department_id,
                      e.department, e.manager_id, m.name AS manager_name,
                      e.annual_leave, e.leave_used, e.shift_id,
                      COALESCE(e.employment_status,'active') AS employment_status,
                      (SELECT u.username FROM users u
                        WHERE u.employee_id = e.employee_id
                        ORDER BY u.username LIMIT 1) AS username,
                      (SELECT u.role FROM users u
                        WHERE u.employee_id = e.employee_id
                        ORDER BY u.username LIMIT 1) AS role
                 FROM employees e
                 LEFT JOIN employees m ON m.employee_id = e.manager_id
                ORDER BY e.employee_id"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def bootstrap_admin(username: str, password: str, name: str = "مسؤول النظام",
                    path=None) -> bool:
    """أول مسؤول على قاعدة فارغة. لا يفعل شيئاً إن وُجد أي حساب.

    يُستدعى عند الإقلاع من متغيرات البيئة، فيدخل صاحب النظام أول مرة
    دون shell على السيرفر. بعد ذلك تُدار الحسابات من الواجهة.
    """
    username = (username or "").strip().lower()
    if not username or not password:
        return False
    if not _USERNAME_RE.match(username):
        raise OnboardingError("ADMIN_USERNAME غير صالح")
    if len(password) < 12:
        raise OnboardingError("ADMIN_PASSWORD يجب ألا يقل عن 12 محرفاً")

    password_hash = auth.hash_password(password)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn = sqlite3.connect(_db(path), isolation_level=None, timeout=10)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                """INSERT INTO users
                   (username, employee_id, employee_name, password_hash, role, created_at,
                    must_change_password)
                   VALUES (?, 'ADMIN-001', ?, ?, 'admin', ?, 1)""",
                (username, name.strip() or "مسؤول النظام", password_hash, now),
            )
            conn.execute("COMMIT")
            return True
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
