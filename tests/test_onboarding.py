"""إضافة موظف حقيقي: الصلاحية، الذرّية، ورفض المكرر وما لا يوجد."""

import sqlite3

import pytest

import onboarding

URL = "/admin/employees"


def _count(db, sql, params=()):
    with sqlite3.connect(db) as c:
        return c.execute(sql, params).fetchone()[0]


def _login(client, username, password):
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def _dept(client, admin):
    r = client.get("/org/departments", headers=admin)
    return r.json()["departments"][0]["department_id"]


def _body(**kw):
    base = {"name": "سارة القحطاني", "job_title": "محللة بيانات",
            "username": "sara.q", "manager_id": "EMP-002"}
    base.update(kw)
    return base


# ---------- الصلاحية ----------

@pytest.mark.parametrize("who", ["employee", "manager"])
def test_non_admin_cannot_add_or_list(api_client, request, who):
    h = request.getfixturevalue(who)
    db = api_client._db
    before = _count(db, "SELECT COUNT(*) FROM employees")
    r = api_client.post(URL, json=_body(username=f"x_{who}", department_id="DEPT-001"), headers=h)
    assert r.status_code == 403
    assert api_client.get(URL, headers=h).status_code == 403
    assert _count(db, "SELECT COUNT(*) FROM employees") == before


def test_requires_login(api_client):
    assert api_client.post(URL, json=_body(department_id="DEPT-001")).status_code == 401


# ---------- المسار السليم ----------

def test_admin_adds_employee_who_can_use_the_system(api_client, admin, manager):
    dept = _dept(api_client, admin)
    r = api_client.post(URL, json=_body(department_id=dept, annual_leave=25), headers=admin)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["employee_id"].startswith("EMP-")
    assert out["password"] and len(out["password"]) >= 12   # مولّدة وتظهر مرة
    assert out["manager_name"] == "نورة العتيبي"

    h = _login(api_client, "sara.q", out["password"])
    me = api_client.get("/auth/me", headers=h).json()
    assert me["id"] == out["employee_id"]
    assert me["department_id"] == dept and me["manager_id"] == "EMP-002"
    assert me["must_change_password"] is True

    # قبل تغيير كلمة المرور: لا شيء غير /auth/me و/auth/password
    blocked = api_client.get("/me/leave", headers=h)
    assert blocked.status_code == 403
    r = api_client.post("/auth/password", headers=h,
                        json={"current_password": out["password"], "new_password": "Sara#2026x"})
    assert r.status_code == 200, r.text
    h = {"Authorization": "Bearer " + r.json()["token"]}

    leave = api_client.get("/me/leave", headers=h)
    assert leave.status_code == 200, leave.text         # كان 404 قبل هذه الميزة

    team = api_client.get("/me/team", headers=manager).json()
    assert out["employee_id"] in str(team)

    listed = {e["employee_id"]: e for e in api_client.get(URL, headers=admin).json()}
    assert listed[out["employee_id"]]["username"] == "sara.q"


def test_given_password_is_not_echoed(api_client, admin):
    r = api_client.post(URL, json=_body(username="fahad", name="فهد", manager_id="",
                                        department_id=_dept(api_client, admin),
                                        password="Strong#Pass1"), headers=admin)
    assert r.status_code == 201, r.text
    assert r.json()["password"] is None
    _login(api_client, "fahad", "Strong#Pass1")


def test_new_department_created_once(api_client, admin):
    db = api_client._db
    r = api_client.post(URL, json=_body(username="dept1", manager_id="",
                                        new_department="الأمن السيبراني"), headers=admin)
    assert r.status_code == 201, r.text
    assert r.json()["department_id"].startswith("DEPT-")
    assert _count(db, "SELECT COUNT(*) FROM departments WHERE name = ?", ("الأمن السيبراني",)) == 1

    again = api_client.post(URL, json=_body(username="dept2", manager_id="",
                                            new_department="الأمن السيبراني"), headers=admin)
    assert again.status_code == 409
    assert _count(db, "SELECT COUNT(*) FROM users WHERE username = 'dept2'") == 0


# ---------- الرفض بلا آثار ----------

def _no_trace(db, username, name):
    assert _count(db, "SELECT COUNT(*) FROM users WHERE username = ?", (username,)) == 0
    assert _count(db, "SELECT COUNT(*) FROM employees WHERE name = ?", (name,)) == 0


def test_duplicate_username_rejected_and_existing_account_kept(api_client, admin):
    db = api_client._db
    hash_before = _count(db, "SELECT password_hash FROM users WHERE username = 'khalid'")
    r = api_client.post(URL, json=_body(username="khalid", name="منتحل",
                                        department_id=_dept(api_client, admin)), headers=admin)
    assert r.status_code == 409
    assert _count(db, "SELECT password_hash FROM users WHERE username = 'khalid'") == hash_before
    assert _count(db, "SELECT COUNT(*) FROM employees WHERE name = 'منتحل'") == 0


@pytest.mark.parametrize("override,status", [
    ({"department_id": "DEPT-999"}, 404),
    ({"manager_id": "EMP-999"}, 404),
    ({"department_id": "DEPT-001", "new_department": "قسم"}, 400),
    ({"department_id": "", "new_department": ""}, 400),
    ({"role": "admin"}, 422),
    ({"username": "مستخدم"}, 400),
    ({"password": "short"}, 400),
    ({"email": "not-an-email"}, 400),
    ({"hire_date": "2026-13-40"}, 400),
    ({"annual_leave": 99}, 422),
])
def test_bad_input_leaves_no_trace(api_client, admin, override, status):
    body = _body(username="ghost.user", name="شبح", department_id="DEPT-001")
    body.update(override)
    r = api_client.post(URL, json=body, headers=admin)
    assert r.status_code == status, r.text
    _no_trace(api_client._db, body["username"].strip().lower(), "شبح")


def test_inactive_manager_rejected(api_client, admin):
    db = api_client._db
    with sqlite3.connect(db) as c:
        c.execute("UPDATE employees SET employment_status='terminated' WHERE employee_id='EMP-006'")
    try:
        r = api_client.post(URL, json=_body(username="ghost2", name="شبح2",
                                            department_id="DEPT-001", manager_id="EMP-006"),
                            headers=admin)
        assert r.status_code == 400
        _no_trace(db, "ghost2", "شبح2")
    finally:
        with sqlite3.connect(db) as c:
            c.execute("UPDATE employees SET employment_status='active' WHERE employee_id='EMP-006'")


def test_atomic_when_account_insert_fails(api_client, admin):
    """فشل إدراج الحساب بعد إدراج الموظف ⇒ لا يبقى موظف يتيم."""
    db = api_client._db
    with sqlite3.connect(db) as c:
        c.execute("""CREATE TRIGGER t_fail BEFORE INSERT ON users
                     WHEN NEW.username = 'boom' BEGIN SELECT RAISE(ABORT, 'boom'); END""")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            onboarding.create_employee(name="يتيم", job_title="x", username="boom",
                                       department_id="DEPT-001", path=db)
        _no_trace(db, "boom", "يتيم")
    finally:
        with sqlite3.connect(db) as c:
            c.execute("DROP TRIGGER t_fail")


def test_ids_are_sequential_and_unique(tmp_path):
    import build_db, migrations
    db = tmp_path / "seq.db"
    build_db.build(db)
    migrations.migrate(db)
    ids = {onboarding.create_employee(name=f"م{i}", job_title="t", username=f"u{i}",
                                      department_id="DEPT-001", password="Password1",
                                      path=db)["employee_id"] for i in range(3)}
    assert len(ids) == 3
    assert ids == {"EMP-007", "EMP-008", "EMP-009"}


# ---------- أول مسؤول ----------

def test_bootstrap_admin_only_on_empty_db(tmp_path):
    import migrations
    db = tmp_path / "boot.db"
    migrations.migrate(db)
    with pytest.raises(onboarding.OnboardingError):
        onboarding.bootstrap_admin("rakan", "short", path=db)
    assert onboarding.bootstrap_admin("", "", path=db) is False
    assert onboarding.bootstrap_admin("Rakan", "a-long-admin-pass", "راكان", path=db) is True
    assert _count(db, "SELECT role FROM users WHERE username='rakan'") == "admin"
    # كلمة المرور في متغيرات البيئة يراها كل من يفتح لوحة الاستضافة: تُغيَّر عند الدخول
    assert _count(db, "SELECT must_change_password FROM users WHERE username='rakan'") == 1
    # وجود أي حساب يمنع التكرار — لا تغيير لكلمة المرور من البيئة لاحقاً
    assert onboarding.bootstrap_admin("rakan", "another-long-pass", path=db) is False
    assert onboarding.bootstrap_admin("other", "another-long-pass", path=db) is False
    assert _count(db, "SELECT COUNT(*) FROM users") == 1


# ---------- النشر ----------

def test_root_serves_ui_same_origin(api_client):
    r = api_client.get("/")
    assert r.status_code == 200
    assert 'window.API_BASE = ""' in r.text
    assert r.headers["x-frame-options"] == "DENY"


def test_cors_allows_patch(api_client):
    r = api_client.options("/sites/x", headers={
        "Origin": "http://localhost:8501",
        "Access-Control-Request-Method": "PATCH",
    })
    assert r.status_code == 200
    assert "PATCH" in r.headers["access-control-allow-methods"]


def test_inactive_department_rejected(api_client, admin):
    db = api_client._db
    with sqlite3.connect(db) as c:
        c.execute("UPDATE departments SET is_active = 0 WHERE department_id = 'DEPT-002'")
    try:
        r = api_client.post(URL, json=_body(username="ghost3", name="شبح3",
                                            department_id="DEPT-002", manager_id=""),
                            headers=admin)
        assert r.status_code == 400
        _no_trace(db, "ghost3", "شبح3")
    finally:
        with sqlite3.connect(db) as c:
            c.execute("UPDATE departments SET is_active = 1 WHERE department_id = 'DEPT-002'")


def test_login_limited_per_account_even_if_ip_changes(api_client, monkeypatch):
    """تزوير العنوان لا يفتح تخميناً غير محدود لحساب واحد."""
    import ratelimit
    ratelimit.login_limiter.reset()
    ips = iter(f"10.0.0.{i}" for i in range(1, 200))
    monkeypatch.setattr(ratelimit, "client_key", lambda request, user=None: "ip:" + next(ips))
    try:
        codes = [api_client.post("/auth/login", json={"username": "khalid", "password": "wrong-pass"}).status_code
                 for _ in range(ratelimit.login_limiter.limit + 2)]
        assert codes[-1] == 429
        # حساب آخر غير متأثر
        ok = api_client.post("/auth/login", json={"username": "noura", "password": "Manager@123"})
        assert ok.status_code == 200
    finally:
        ratelimit.login_limiter.reset()


def test_backup_admin_only_and_valid(api_client, admin, employee, manager, tmp_path):
    assert api_client.get("/admin/backup", headers=employee).status_code == 403
    assert api_client.get("/admin/backup", headers=manager).status_code == 403
    r = api_client.get("/admin/backup", headers=admin)
    assert r.status_code == 200
    f = tmp_path / "b.db"
    f.write_bytes(r.content)
    assert _count(f, "SELECT COUNT(*) FROM users") >= 4
    assert _count(f, "PRAGMA integrity_check") == "ok"
