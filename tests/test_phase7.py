"""المرحلة 7: كلمة المرور، سجل العمليات، التنبيهات، الورديات، التقرير الشهري.

كل ضمان يُختبر من جهة الخادم: الواجهة لا تُعدّ حاجزاً.
"""

import io
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

import auth
import ratelimit
import shifts


def _q(db, sql, params=()):
    with sqlite3.connect(db) as c:
        return c.execute(sql, params).fetchall()


def _login(client, username, password):
    ratelimit.login_limiter.reset()
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _h(token):
    return {"Authorization": "Bearer " + token}


@pytest.fixture()
def fresh_user(api_client):
    """حساب مستقل لكل اختبار يغيّر كلمة المرور — لا يمسّ حسابات الآخرين."""
    import secrets
    name = "u" + secrets.token_hex(3)
    auth.create_user(name, "EMP-005", "موظف اختبار", "Start#Pass1", "employee", api_client._db)
    return name


# ===================== كلمة المرور =====================

def test_change_password_rotates_tokens(api_client, fresh_user):
    old = _login(api_client, fresh_user, "Start#Pass1")["token"]
    assert api_client.get("/me/leave", headers=_h(old)).status_code == 200

    bad = api_client.post("/auth/password", headers=_h(old),
                          json={"current_password": "wrong", "new_password": "New#Pass2x"})
    assert bad.status_code == 403

    r = api_client.post("/auth/password", headers=_h(old),
                        json={"current_password": "Start#Pass1", "new_password": "New#Pass2x"})
    assert r.status_code == 200, r.text
    new = r.json()["token"]

    # الرمز القديم مرفوض فوراً — على كل الأجهزة
    assert api_client.get("/auth/me", headers=_h(old)).status_code == 401
    assert api_client.get("/auth/me", headers=_h(new)).status_code == 200
    _login(api_client, fresh_user, "New#Pass2x")


@pytest.mark.parametrize("new", ["short1", "12345678901", "aaaaaaaaaa", "SAME"])
def test_weak_or_same_password_rejected(api_client, fresh_user, new):
    tok = _login(api_client, fresh_user, "Start#Pass1")["token"]
    new = fresh_user if new == "SAME" else new
    r = api_client.post("/auth/password", headers=_h(tok),
                        json={"current_password": "Start#Pass1", "new_password": new})
    assert r.status_code == 400
    _login(api_client, fresh_user, "Start#Pass1")     # لم تتغيّر


def test_forced_change_blocks_everything_else(api_client, fresh_user):
    _q(api_client._db, "UPDATE users SET must_change_password = 1 WHERE username = ?", (fresh_user,))
    body = _login(api_client, fresh_user, "Start#Pass1")
    assert body["must_change_password"] is True
    tok = body["token"]
    for method, url in [("get", "/me/leave"), ("get", "/me/attendance"),
                        ("get", "/me/notifications"), ("post", "/agent")]:
        r = getattr(api_client, method)(url, headers=_h(tok),
                                        **({"json": {"question": "مرحبا"}} if method == "post" else {}))
        assert r.status_code == 403, (url, r.status_code)
        assert r.headers.get("x-password-change") == "required"
    assert api_client.get("/auth/me", headers=_h(tok)).json()["must_change_password"] is True

    r = api_client.post("/auth/password", headers=_h(tok),
                        json={"current_password": "Start#Pass1", "new_password": "Fresh#Pass9"})
    assert r.status_code == 200
    assert api_client.get("/me/leave", headers=_h(r.json()["token"])).status_code == 200


def test_admin_reset(api_client, admin, manager, fresh_user):
    victim = _login(api_client, fresh_user, "Start#Pass1")["token"]
    assert api_client.post(f"/admin/users/{fresh_user}/reset-password",
                           headers=manager).status_code == 403
    r = api_client.post(f"/admin/users/{fresh_user}/reset-password", headers=admin)
    assert r.status_code == 200
    pw = r.json()["password"]
    assert api_client.get("/auth/me", headers=_h(victim)).status_code == 401
    import time
    time.sleep(1.1)       # الإبطال يشمل ثانية إعادة التعيين كلها
    body = _login(api_client, fresh_user, pw)
    assert body["must_change_password"] is True
    assert api_client.post("/admin/users/sysadmin/reset-password",
                           headers=admin).status_code == 400
    assert api_client.post("/admin/users/nobody/reset-password",
                           headers=admin).status_code == 404


def test_deleted_account_token_dies_immediately(api_client, admin, fresh_user):
    tok = _login(api_client, fresh_user, "Start#Pass1")["token"]
    assert api_client.delete(f"/auth/users/{fresh_user}", headers=admin).status_code == 204
    assert api_client.get("/auth/me", headers=_h(tok)).status_code == 401


def test_role_change_invalidates_token(api_client, fresh_user):
    tok = _login(api_client, fresh_user, "Start#Pass1")["token"]
    _q(api_client._db, "UPDATE users SET role = 'manager' WHERE username = ?", (fresh_user,))
    assert api_client.get("/auth/me", headers=_h(tok)).status_code == 401


def test_admin_created_account_must_change(api_client, admin):
    r = api_client.post("/auth/users", headers=admin, json={
        "username": "admin2", "employee_name": "مسؤول ثانٍ", "role": "admin",
        "password": "Admin2#Pass99"})
    assert r.status_code == 201, r.text
    assert _login(api_client, "admin2", "Admin2#Pass99")["must_change_password"] is True


# ===================== سجل العمليات =====================

def test_audit_records_actions_with_token_identity(api_client, admin, manager, employee):
    ratelimit.login_limiter.reset()
    api_client.post("/auth/login", json={"username": "khalid", "password": "nope-nope"})
    api_client.post("/sites", headers=admin, json={
        "name": "مكتب اختبار", "latitude": 24.7, "longitude": 46.7, "radius_m": 200})

    r = api_client.get("/admin/audit", headers=admin)
    assert r.status_code == 200
    rows = r.json()["entries"]
    by_action = {e["action"]: e for e in rows}
    assert by_action["site.create"]["actor"] == "sysadmin"
    assert by_action["site.create"]["actor_role"] == "admin"
    assert by_action["login.failed"]["target"] == "khalid"

    assert api_client.get("/admin/audit", headers=manager).status_code == 403
    assert api_client.get("/admin/audit", headers=employee).status_code == 403

    only = api_client.get("/admin/audit?action=site.create", headers=admin).json()["entries"]
    assert only and all(e["action"] == "site.create" for e in only)


def test_audit_is_append_only(api_client):
    db = api_client._db
    with pytest.raises(sqlite3.IntegrityError):
        _q(db, "UPDATE audit_log SET actor = 'x'")
    with pytest.raises(sqlite3.IntegrityError):
        _q(db, "DELETE FROM audit_log")


# ===================== التنبيهات =====================

def test_correction_notifies_manager_then_employee(api_client, employee, manager, other_employee):
    before = api_client.get("/me/notifications", headers=manager).json()["unread"]
    r = api_client.post("/attendance/corrections", headers=employee, json={
        "kind": "missing_check_in", "reason": "نسيت التسجيل صباحاً عند الوصول",
        "requested_check_in_at": "2026-12-01T05:00:00+00:00"})
    assert r.status_code in (200, 201), r.text
    cid = r.json()["correction_id"] if "correction_id" in r.json() else r.json()["id"]

    inbox = api_client.get("/me/notifications", headers=manager).json()
    assert inbox["unread"] == before + 1
    assert inbox["items"][0]["kind"] == "correction.submitted"
    assert "خالد" in inbox["items"][0]["title"]

    # موظف آخر لا يرى تنبيهات غيره
    assert all(i["kind"] != "correction.submitted"
               for i in api_client.get("/me/notifications", headers=other_employee).json()["items"])

    rv = api_client.post(f"/attendance/corrections/{cid}/review", headers=manager,
                         json={"decision": "reject", "note": "لا يوجد ما يثبت الحضور"})
    assert rv.status_code == 200, rv.text
    mine = api_client.get("/me/notifications", headers=employee).json()
    assert mine["items"][0]["kind"] == "correction.reviewed"
    assert mine["items"][0]["route"] == "attendance"


def test_mark_read_only_touches_own(api_client, employee, manager):
    mgr_items = api_client.get("/me/notifications", headers=manager).json()
    ids = [i["id"] for i in mgr_items["items"] if not i["read_at"]]
    assert ids
    # الموظف يحاول تعليم تنبيهات مديره
    r = api_client.post("/me/notifications/read", headers=employee, json={"ids": ids})
    assert r.json()["marked"] == 0
    assert api_client.get("/me/notifications", headers=manager).json()["unread"] == mgr_items["unread"]
    api_client.post("/me/notifications/read", headers=manager, json={"ids": []})
    assert api_client.get("/me/notifications", headers=manager).json()["unread"] == 0


def test_leave_submit_and_review_notify(api_client, manager, employee):
    import tools
    start = (date.today() + timedelta(days=40)).isoformat()
    out = tools.submit_leave_request("خالد الدوسري", start, 2, "سفر",
                                     actor={"employee_id": "EMP-003", "role": "employee",
                                            "name": "خالد الدوسري", "sub": "khalid"})
    assert out.get("submitted"), out
    top = api_client.get("/me/notifications", headers=manager).json()["items"][0]
    assert top["kind"] == "leave.submitted" and top["route"] == "approvals"

    r = api_client.post(f"/leave/{out['request_id']}/review", headers=manager,
                        json={"decision": "approve", "note": ""})
    assert r.status_code == 200, r.text
    top = api_client.get("/me/notifications", headers=employee).json()["items"][0]
    assert top["kind"] == "leave.reviewed" and "اعتُمدت" in top["title"]
    assert any(e["action"] == "leave.review"
               for e in _audit(api_client))


def _audit(api_client):
    return [dict(zip(("action", "actor"), r))
            for r in _q(api_client._db, "SELECT action, actor FROM audit_log")]


# ===================== الورديات =====================

def test_shift_admin_only_and_validation(api_client, admin, manager):
    body = {"name": "صباحي", "start_time": "07:00", "end_time": "15:00",
            "days": "01234", "grace_minutes": 15}
    assert api_client.post("/shifts", headers=manager, json=body).status_code == 403
    assert api_client.get("/shifts", headers=manager).status_code == 403
    r = api_client.post("/shifts", headers=admin, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["minutes"] == 480
    assert api_client.post("/shifts", headers=admin, json=body).status_code == 409
    for bad in ({"start_time": "25:00"}, {"days": "9"}, {"end_time": "07:00"}):
        assert api_client.post("/shifts", headers=admin,
                               json={**body, "name": "س" + str(len(bad)) + list(bad)[0], **bad}
                               ).status_code in (400, 422)


def test_assign_shift_and_my_attendance(api_client, admin, manager, employee):
    sid = next(s["shift_id"] for s in api_client.get("/shifts", headers=admin).json()["shifts"]
               if s["name"] == "صباحي")
    assert api_client.put("/admin/employees/EMP-003/shift", headers=manager,
                          json={"shift_id": sid}).status_code == 403
    assert api_client.put("/admin/employees/EMP-999/shift", headers=admin,
                          json={"shift_id": sid}).status_code == 404
    r = api_client.put("/admin/employees/EMP-003/shift", headers=admin, json={"shift_id": sid})
    assert r.status_code == 200
    mine = api_client.get("/me/attendance", headers=employee).json()
    assert mine["shift"]["name"] == "صباحي"
    assert api_client.get("/auth/me", headers=employee).json()["shift"]["shift_id"] == sid

    # الموقوفة لا تُعيَّن، وتُعامل كأن لا وردية
    api_client.patch(f"/shifts/{sid}", headers=admin, json={"is_active": False})
    assert api_client.get("/me/attendance", headers=employee).json()["shift"] is None
    assert api_client.put("/admin/employees/EMP-001/shift", headers=admin,
                          json={"shift_id": sid}).status_code == 400
    api_client.patch(f"/shifts/{sid}", headers=admin, json={"is_active": True})


MORNING = {"name": "x", "start_time": "07:00", "end_time": "15:00",
           "days": "01234", "grace_minutes": 15}
NIGHT = {"name": "n", "start_time": "22:00", "end_time": "06:00",
         "days": "0123456", "grace_minutes": 10}
SUNDAY = date(2026, 12, 20)        # الأحد


def _rec(cin, cout=None, verdict="inside", out_verdict=None):
    return {"check_in_at": cin, "check_out_at": cout, "in_verdict": verdict,
            "out_verdict": out_verdict}


def test_day_status_lateness_in_local_time():
    # الرياض +3: 07:20 محلياً = 04:20Z
    st = shifts.day_status([_rec("2026-12-20T04:20:00+00:00", "2026-12-20T11:30:00+00:00")],
                           MORNING, SUNDAY)
    assert st["late_minutes"] == 20
    assert st["early_leave_minutes"] == 30          # 14:30 بدل 15:00
    assert st["worked_minutes"] == 430

    within = shifts.day_status([_rec("2026-12-20T04:10:00+00:00", "2026-12-20T12:05:00+00:00")],
                               MORNING, SUNDAY)
    assert within["late_minutes"] == 0 and within["early_leave_minutes"] == 0

    assert shifts.day_status([], MORNING, SUNDAY)["absent"] is True
    friday = shifts.day_status([], MORNING, date(2026, 12, 25))
    assert friday["scheduled"] is False and friday["absent"] is False

    # المرفوضة لا تُحسب حضوراً
    rej = shifts.day_status([_rec("2026-12-20T04:00:00+00:00", verdict="outside")], MORNING, SUNDAY)
    assert rej["absent"] is True and rej["rejected_attempts"] == 1

    # جلسة مفتوحة: لا حكم بالخروج المبكر بعد
    open_ = shifts.day_status([_rec("2026-12-20T04:00:00+00:00")], MORNING, SUNDAY)
    assert open_["early_leave_minutes"] == 0


def test_night_shift_crosses_midnight():
    assert shifts.duration_minutes(NIGHT) == 480
    # 22:30 محلياً الأحد = 19:30Z، والنهاية 06:00 الاثنين محلياً = 03:00Z الاثنين
    st = shifts.day_status([_rec("2026-12-20T19:30:00+00:00", "2026-12-21T03:00:00+00:00")],
                           NIGHT, SUNDAY)
    assert st["late_minutes"] == 30
    assert st["early_leave_minutes"] == 0
    assert st["worked_minutes"] == 450


def test_team_attendance_shows_lateness(api_client, admin, manager, monkeypatch):
    import attendance
    monkeypatch.setattr(attendance, "DB_PATH", api_client._db)
    sid = next(s["shift_id"] for s in api_client.get("/shifts", headers=admin).json()["shifts"]
               if s["name"] == "صباحي")
    api_client.put("/admin/employees/EMP-003/shift", headers=admin, json={"shift_id": sid})
    _q(api_client._db,
       """INSERT INTO attendance_records (employee_id, check_in_at, check_out_at, in_verdict,
              out_verdict, created_at) VALUES ('EMP-003', '2026-12-20T04:40:00+00:00',
              '2026-12-20T12:00:00+00:00', 'inside', 'inside', '2026-12-20T04:40:00+00:00')""")
    rows = api_client.get(
        "/team/attendance?start=2026-12-19T21:00:00%2B00:00&end=2026-12-20T21:00:00%2B00:00",
        headers=manager).json()["records"]
    mine = [r for r in rows if r["employee_id"] == "EMP-003"]
    assert mine
    assert mine[0]["late_minutes"] == 40


# ===================== التقرير الشهري =====================

def _wb(content):
    from openpyxl import load_workbook
    return load_workbook(io.BytesIO(content))


def test_report_scope(api_client, admin, manager, employee):
    assert api_client.get("/reports/attendance?month=2026-12", headers=employee).status_code == 403
    assert api_client.get("/reports/attendance?month=2026-13", headers=manager).status_code == 400

    r = api_client.get("/reports/attendance?month=2026-12", headers=manager)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml")
    ids = {row[0].value for row in _wb(r.content)["الملخص"].iter_rows(min_row=5) if row[0].value}
    assert "EMP-003" in ids and "EMP-001" in ids
    assert "EMP-004" not in ids and "EMP-006" not in ids     # خارج شجرتها

    everyone = api_client.get("/reports/attendance?month=2026-12", headers=admin)
    ids_all = {row[0].value for row in _wb(everyone.content)["الملخص"].iter_rows(min_row=5)
               if row[0].value}
    assert ids <= ids_all and "EMP-004" in ids_all


def test_report_contents(api_client, manager):
    wb = _wb(api_client.get("/reports/attendance?month=2026-12", headers=manager).content)
    s = wb["الملخص"]
    assert s.sheet_view.rightToLeft
    head = [c.value for c in s[4]]
    row = next(r for r in s.iter_rows(min_row=5, values_only=True) if r[0] == "EMP-003")
    rec = dict(zip(head, row))
    assert rec["الوردية"] == "صباحي"
    assert rec["أيام التأخير"] >= 1 and rec["دقائق التأخير"] >= 40
    daily = [r for r in wb["اليومي"].iter_rows(min_row=2, values_only=True) if r[0] == "EMP-003"]
    day20 = next(r for r in daily if r[2] == "2026-12-20")
    assert day20[4] == "07:40" and day20[9] == "حضور"


def test_report_future_days_not_absent(api_client, manager):
    future = (date.today() + timedelta(days=62)).strftime("%Y-%m")
    wb = _wb(api_client.get(f"/reports/attendance?month={future}", headers=manager).content)
    head = [c.value for c in wb["الملخص"][4]]
    for r in wb["الملخص"].iter_rows(min_row=5, values_only=True):
        if r[0]:
            assert dict(zip(head, r))["غياب (أيام)"] == 0


def test_report_today_not_absent_yet(api_client, admin, manager, monkeypatch):
    """اليوم الجاري لا يُحسب غياباً قبل انتهائه."""
    import reports
    sid = next(s["shift_id"] for s in api_client.get("/shifts", headers=admin).json()["shifts"]
               if s["name"] == "صباحي")
    api_client.put("/admin/employees/EMP-001/shift", headers=admin, json={"shift_id": sid})
    monkeypatch.setattr(reports.shifts, "today_local", lambda: date(2026, 12, 1))   # الثلاثاء
    wb = _wb(api_client.get("/reports/attendance?month=2026-12", headers=manager).content)
    head = [c.value for c in wb["الملخص"][4]]
    row = next(r for r in wb["الملخص"].iter_rows(min_row=5, values_only=True) if r[0] == "EMP-001")
    assert dict(zip(head, row))["غياب (أيام)"] == 0

    monkeypatch.setattr(reports.shifts, "today_local", lambda: date(2026, 12, 2))
    wb = _wb(api_client.get("/reports/attendance?month=2026-12", headers=manager).content)
    row = next(r for r in wb["الملخص"].iter_rows(min_row=5, values_only=True) if r[0] == "EMP-001")
    assert dict(zip(head, row))["غياب (أيام)"] == 1            # الثلاثاء مضى بلا حضور


def test_mark_read_ids_scoped_to_recipient(api_client, tmp_path):
    import notify
    import migrations
    db = tmp_path / "n.db"
    migrations.migrate(db)
    notify.push("A", "k", "لـ A", path=db)
    notify.push("B", "k", "لـ B", path=db)
    ids = [r[0] for r in _q(db, "SELECT id FROM notifications")]
    assert notify.mark_read("A", ids, path=db) == 1
    assert notify.inbox("B", path=db)["unread"] == 1


def test_report_ignores_days_before_hire(api_client, admin, manager, monkeypatch):
    import reports
    _q(api_client._db, "UPDATE employees SET hire_date = '2026-12-02' WHERE employee_id = 'EMP-001'")
    monkeypatch.setattr(reports.shifts, "today_local", lambda: date(2026, 12, 3))
    wb = _wb(api_client.get("/reports/attendance?month=2026-12", headers=manager).content)
    head = [c.value for c in wb["الملخص"][4]]
    row = next(r for r in wb["الملخص"].iter_rows(min_row=5, values_only=True) if r[0] == "EMP-001")
    assert dict(zip(head, row))["غياب (أيام)"] == 1      # الأربعاء 2 فقط، لا الثلاثاء 1
