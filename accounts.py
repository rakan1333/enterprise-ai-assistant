"""كلمات المرور وحالة الحساب — خارج auth.py (محمي) ودون تعديله.

ثلاثة ضمانات:
1) الحساب الذي أنشأه غيره (must_change_password) لا يعمل إلا بعد تغييرها.
2) تغيير كلمة المرور أو إعادة تعيينها يُبطل كل رمز صادر قبلها.
3) الرمز لحساب محذوف أو تغيّر دوره يُرفض فوراً، لا بعد انتهاء صلاحيته.

الضمانان 2 و3 يُفرضان في api.current_user عبر token_state.
"""

import sqlite3
import time
from pathlib import Path

import auth
import seed_users

MIN_LENGTH = 8


class AccountError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _db(path) -> Path:
    return Path(path) if path else auth.DB_PATH


def token_state(username: str, path=None) -> dict | None:
    """ما يلزم للتحقق من رمز: الدور الحالي، وتاريخ آخر تغيير، والإجبار."""
    conn = sqlite3.connect(_db(path))
    try:
        row = conn.execute(
            """SELECT role, COALESCE(must_change_password, 0), password_changed_at
                 FROM users WHERE username = ?""",
            (username,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {"role": row[0], "must_change": bool(row[1]), "changed_at": row[2]}


def token_is_stale(claims: dict, state: dict) -> bool:
    changed = state.get("changed_at")
    iat = claims.get("iat")
    if not changed:
        return False
    if not isinstance(iat, (int, float)):
        return True
    # ثوانٍ صحيحة في الاثنين: الرمز الجديد يصدر في ثانية التغيير نفسها
    return int(iat) < int(changed)


def _check_new(new: str, username: str, current: str | None = None) -> None:
    if len(new) < MIN_LENGTH:
        raise AccountError(f"كلمة المرور {MIN_LENGTH} محارف على الأقل")
    if len(new) > 200:
        raise AccountError("كلمة المرور طويلة جداً")
    if new.strip().lower() == username.lower():
        raise AccountError("كلمة المرور لا تكون اسم المستخدم")
    if current is not None and new == current:
        raise AccountError("اختر كلمة مرور مختلفة عن الحالية")
    if new.isdigit() or len(set(new)) < 4:
        raise AccountError("كلمة المرور ضعيفة — اخلط حروفاً وأرقاماً")


def change_password(username: str, current: str, new: str, path=None) -> int:
    """يغيّر كلمة المرور بعد التحقق من الحالية. يعيد وقت التغيير."""
    _check_new(new, username, current)
    conn = sqlite3.connect(_db(path))
    try:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE username = ?", (username,)
        ).fetchone()
    finally:
        conn.close()
    if not row or not auth.verify_password(current, row[0]):
        raise AccountError("كلمة المرور الحالية غير صحيحة", 403)

    new_hash = auth.hash_password(new)
    now = int(time.time())
    conn = sqlite3.connect(_db(path), isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        # CAS على التجزئة القديمة: تغييران متزامنان لا يمرّ إلا أولهما
        cur = conn.execute(
            """UPDATE users SET password_hash = ?, must_change_password = 0,
                                password_changed_at = ?
                WHERE username = ? AND password_hash = ?""",
            (new_hash, now, username, row[0]),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK")
            raise AccountError("تغيّرت كلمة المرور للتو — أعد المحاولة", 409)
        conn.execute("COMMIT")
    except AccountError:
        raise
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return now


def reset_password(username: str, actor_username: str, path=None) -> str:
    """المسؤول يعيد التعيين: كلمة جديدة مولّدة، إجبار على التغيير، وإبطال الرموز."""
    if username == actor_username:
        raise AccountError("غيّر كلمة مرورك من الإعدادات، لا من هنا")
    password = seed_users.generate_password()
    new_hash = auth.hash_password(password)
    conn = sqlite3.connect(_db(path))
    try:
        with conn:
            cur = conn.execute(
                """UPDATE users SET password_hash = ?, must_change_password = 1,
                                    password_changed_at = ?
                    WHERE username = ?""",
                # +1: كل رمز صدر حتى هذه الثانية يسقط. الدخول الجديد بعدها بثانية
                (new_hash, int(time.time()) + 1, username),
            )
        if cur.rowcount != 1:
            raise AccountError("الحساب غير موجود", 404)
    finally:
        conn.close()
    return password


def require_change(username: str, path=None) -> None:
    """يعلّم حساباً أنشأه غيره: لا عمل قبل تغيير كلمة المرور."""
    conn = sqlite3.connect(_db(path))
    try:
        with conn:
            conn.execute("UPDATE users SET must_change_password = 1 WHERE username = ?",
                         (username,))
    finally:
        conn.close()
