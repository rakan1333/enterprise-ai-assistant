"""تنبيهات داخل النظام. المستلم معرّف موظف، ولا يقرأ أحد تنبيهات غيره.

الإنشاء يحدث بعد نجاح العملية الأصلية، وفشله لا يُفشلها (كسجل العمليات).
"""

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import tools

log = logging.getLogger(__name__)

KEEP_PER_RECIPIENT = 200


def _db(path) -> Path:
    return Path(path) if path else tools.DB_PATH


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def push(recipient: str | None, kind: str, title: str, body: str = "",
         route: str = "", path=None) -> None:
    if not recipient:
        return
    try:
        conn = sqlite3.connect(_db(path), timeout=10)
        try:
            with conn:
                conn.execute(
                    """INSERT INTO notifications (recipient, kind, title, body, route, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (recipient, kind, title[:120], (body or "")[:400], route[:40], _now()),
                )
                # سقف لكل مستلم: الأقدم المقروء يُحذف أولاً
                conn.execute(
                    """DELETE FROM notifications WHERE recipient = ? AND read_at IS NOT NULL
                         AND id NOT IN (SELECT id FROM notifications WHERE recipient = ?
                                        ORDER BY id DESC LIMIT ?)""",
                    (recipient, recipient, KEEP_PER_RECIPIENT),
                )
        finally:
            conn.close()
    except Exception:
        log.exception("تعذّر إنشاء تنبيه %s لـ %s", kind, recipient)


def manager_of(employee_id: str, path=None) -> str | None:
    conn = sqlite3.connect(_db(path))
    try:
        row = conn.execute("SELECT manager_id FROM employees WHERE employee_id = ?",
                           (employee_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else None


def name_of(employee_id: str, path=None) -> str:
    conn = sqlite3.connect(_db(path))
    try:
        row = conn.execute("SELECT name FROM employees WHERE employee_id = ?",
                           (employee_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else employee_id


def inbox(recipient: str, limit: int = 30, path=None) -> dict:
    conn = sqlite3.connect(_db(path))
    conn.row_factory = sqlite3.Row
    try:
        items = [dict(r) for r in conn.execute(
            """SELECT id, kind, title, body, route, created_at, read_at
                 FROM notifications WHERE recipient = ? ORDER BY id DESC LIMIT ?""",
            (recipient, max(1, min(limit, 100))))]
        unread = conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE recipient = ? AND read_at IS NULL",
            (recipient,)).fetchone()[0]
    finally:
        conn.close()
    return {"unread": unread, "items": items}


def mark_read(recipient: str, ids: list[int] | None = None, path=None) -> int:
    """يعلّم تنبيهات المستلم وحده مقروءة — شرط recipient في كل تحديث."""
    conn = sqlite3.connect(_db(path))
    try:
        with conn:
            if ids:
                marks = ",".join("?" * len(ids))
                cur = conn.execute(
                    f"""UPDATE notifications SET read_at = ?
                         WHERE recipient = ? AND read_at IS NULL AND id IN ({marks})""",
                    (_now(), recipient, *ids))
            else:
                cur = conn.execute(
                    "UPDATE notifications SET read_at = ? WHERE recipient = ? AND read_at IS NULL",
                    (_now(), recipient))
        return cur.rowcount
    finally:
        conn.close()
