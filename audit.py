"""سجل العمليات: من فعل ماذا، على من، ومتى. إلحاق فقط.

الجدول محمي بمُطلِقين يمنعان التعديل والحذف (migration 008). الهوية
تؤخذ من الرمز الموقّع بعد التحقق منه، لا من جسم الطلب.

فشل التسجيل لا يُفشل العملية الأصلية: العملية تمّت فعلاً، وإسقاطها بعد
تمامها أسوأ. لكنه يُسجَّل خطأً في سجلات الخادم ليُرى.
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import tools

log = logging.getLogger(__name__)

# الأسماء المعروضة. أي فعل غير مدرج يُعرض باسمه الخام.
ACTIONS = {
    "employee.create": "إضافة موظف",
    "account.create": "إنشاء حساب",
    "account.delete": "حذف حساب",
    "password.change": "تغيير كلمة المرور",
    "password.reset": "إعادة تعيين كلمة المرور",
    "login.failed": "محاولة دخول فاشلة",
    "leave.review": "قرار إجازة",
    "correction.review": "قرار تصحيح حضور",
    "site.create": "إضافة موقع",
    "site.update": "تعديل موقع",
    "site.deactivate": "إيقاف موقع",
    "document.upload": "رفع مستند",
    "document.delete": "حذف مستند",
    "backup.download": "تنزيل نسخة احتياطية",
    "shift.create": "إضافة وردية",
    "shift.update": "تعديل وردية",
    "shift.assign": "تعيين وردية",
    "report.download": "تنزيل تقرير",
}


def _db(path) -> Path:
    return Path(path) if path else tools.DB_PATH


def record(actor: dict | None, action: str, target: str = "", detail=None,
           path=None) -> None:
    """actor: الهوية المستخرجة من الرمز، أو None لما قبل الدخول."""
    actor = actor or {}
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False, default=str)
    try:
        conn = sqlite3.connect(_db(path), timeout=10)
        try:
            with conn:
                conn.execute(
                    """INSERT INTO audit_log
                       (at, actor, actor_name, actor_role, action, target, detail)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     actor.get("sub") or "-", actor.get("name"), actor.get("role"),
                     action, (target or "")[:200], (detail or "")[:2000] or None),
                )
        finally:
            conn.close()
    except Exception:
        log.exception("تعذّر تسجيل العملية %s على %s", action, target)


def entries(action: str = "", actor: str = "", start: str = "", end: str = "",
            limit: int = 200, before_id: int | None = None, path=None) -> list[dict]:
    sql = "SELECT id, at, actor, actor_name, actor_role, action, target, detail FROM audit_log"
    where, params = [], []
    if action:
        where.append("action = ?"); params.append(action)
    if actor:
        where.append("actor = ?"); params.append(actor)
    if start:
        where.append("at >= ?"); params.append(start)
    if end:
        where.append("at < ?"); params.append(end)
    if before_id:
        where.append("id < ?"); params.append(before_id)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))

    conn = sqlite3.connect(_db(path))
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()
    for r in rows:
        r["label"] = ACTIONS.get(r["action"], r["action"])
    return rows
