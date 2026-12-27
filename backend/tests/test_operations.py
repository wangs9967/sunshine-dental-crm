import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import operations
from app.auth.member import _source_employee
from app.auth.wechat import invitation_image
from app.db.models import EmployeeQrToken, FollowupTask, OperationLog
from app.http import APIError, DirectoryAccessLogFilter
from app.main import app
from test_assignments import payload
from test_auth import AuthFixture, auth, auth_infrastructure, bearer
from test_member_registration import login, register, wechat
from test_permissions import add_employee, add_member, phones


def test_operational_access_and_transfer(auth: AuthFixture, phones: None, monkeypatch: pytest.MonkeyPatch):
    with Session(auth.engine) as db:
        account, staff = add_employee(db)
        _, target = add_employee(db)
        manager, _ = add_employee(db, "manager")
        member = add_member(db)
        for status in ("pending", "postponed", "completed", "ignored"):
            db.add(FollowupTask(member_id=member, assigned_staff_id=staff, task_type="manual",
                                status=status, title="test", scheduled_at=datetime.now(UTC), dedupe_key=uuid4().hex))
        db.add(OperationLog(actor_role="admin", module="test", action="legacy",
                            request_id="secret-text", summary="secret-text"))
        db.commit()
    admin = bearer(auth.tokens.access_token)
    worker = bearer(auth.service.issue(account, "employee", "miniprogram").access_token)
    lead = bearer(auth.service.issue(manager, "manager", "admin_web").access_token)
    client = auth.client
    base = f"/api/v1/customers/{member}"
    status = base + "/status"
    assigned = client.post(base + "/transfer", headers=admin, json=payload(staff, None))
    current = assigned.json()["data"]["current_assignment"]["id"]
    for body in ({}, {"deal_status": None}, {"visit_status": "bad"}, {"name": "bad"}):
        assert client.patch(status, headers=worker, json=body).status_code == 422
    change = {"visit_status": "visited"}
    assert client.post(status, headers=worker, json=change).status_code == 405
    result = client.post(status, headers={**worker, "X-HTTP-Method-Override": "PATCH"}, json=change)
    data = result.json()["data"]
    assert (data["visit_status"], data["consume_status"], data["deal_status"]) == ("visited", "not_consumed", "not_dealt")
    assert client.patch(status, headers=lead, json={"consume_status": "consumed"}).status_code == 200

    entered, resume = Event(), Event()
    original = operations.lock_member

    def delayed(db, mid):
        entered.set()
        assert resume.wait(10)
        original(db, mid)

    monkeypatch.setattr(operations, "lock_member", delayed)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.patch, status, headers=worker, json={"deal_status": "dealt"})
        assert entered.wait(10)
        try:
            assert client.post(base + "/transfer", headers=lead, json=payload(target, current)).status_code == 200
        finally:
            resume.set()
        assert pending.result().status_code == 404
    assert client.get(base, headers=admin).json()["data"]["deal_status"] == "not_dealt"

    prefix = "/api/v1/admin/"
    for route in ("roles", "settings", "audit-logs"):
        for denied in (worker, lead):
            assert client.get(prefix + route, headers=denied).status_code == 403
    assert client.get(prefix + "dashboard", headers=worker).status_code == 403
    for headers in (admin, lead):
        metrics = client.get(prefix + "dashboard", headers=headers).json()["data"]
        assert metrics["members"] >= 1 and metrics["as_of"]
        assert metrics["pending_tasks"] == 2
        assert metrics["published_products"] == metrics["pending_orders"] == 0
    assert client.get(prefix + "settings", headers=admin).json()["data"] == {"BUSINESS_TIMEZONE": "Asia/Shanghai"}
    roles = client.get(prefix + "roles", headers=admin).json()["data"]
    assert [row["role"] for row in roles if "R18" in row["permissions"]] == ["admin"]
    logs = client.get(prefix + "audit-logs", headers=admin, params={
        "module": "customers", "action": "update_status", "actor_account_id": str(account),
        "from": "2000-01-01T00:00:00Z", "to": "2100-01-01T00:00:00Z",
    })
    assert logs.headers["cache-control"] == "no-store"
    item, = logs.json()["data"]["items"]
    assert item["target_id"] == str(member)
    assert not {"before_data", "after_data", "summary"}.intersection(item)
    assert item["request_id"] == result.headers["X-Request-ID"] and item["outcome"] == "success"
    legacy = client.get(prefix + "audit-logs?module=test", headers=admin)
    assert "secret-text" not in legacy.text
    assert legacy.json()["data"]["items"][0]["outcome"] is None


def test_source_rotation(auth: AuthFixture, monkeypatch: pytest.MonkeyPatch):
    settings = app.state.auth_settings
    monkeypatch.setattr(settings, "wechat_app_id", "")
    monkeypatch.setattr(settings, "clinic_phone", None)
    public = auth.client.get("/api/v1/clinic-profile").json()["data"]
    assert public["phone"] is None and set(public) == {"phone", "address", "name", "latitude", "longitude", "privacy", "terms"}
    with Session(auth.engine) as db:
        account, staff = add_employee(db)
        db.commit()
    headers = bearer(auth.service.issue(account, "employee", "miniprogram").access_token)
    base = "/api/v1/staff/me/"
    rotate = base + "qr-token/rotate"
    assert auth.client.post(rotate, headers=headers).status_code == 503
    scenes: list[str] = []

    def generate(scene, config):
        scenes.append(scene)
        if len(scenes) == 3:
            raise APIError(502, "WECHAT_UNAVAILABLE", "test")
        return b"sample"

    monkeypatch.setattr(operations, "invitation_image", generate)
    for _ in range(2):
        response = auth.client.post(rotate, headers=headers)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert scenes[-1] not in response.text
    assert auth.client.post(rotate, headers=headers).status_code == 502
    state = auth.client.get(base + "qr-code", headers=headers).json()["data"]
    assert state["status"] == "active" and "image" not in state
    with Session(auth.engine) as db:
        assert _source_employee(db, scenes[0]) is None
        assert _source_employee(db, scenes[1]) == staff
        assert _source_employee(db, scenes[2]) is None
        db.scalars(select(EmployeeQrToken).filter_by(staff_id=staff, revoked_at=None)).one()
        for log in db.scalars(select(OperationLog).filter_by(target_id=staff)):
            assert all(scene not in str(vars(log)) for scene in scenes)


def test_registration_waits_for_rotation_and_concurrent_issuance(auth, wechat, monkeypatch):
    headers = bearer(auth.tokens.access_token)
    path = "/api/v1/staff/me/qr-token/rotate"
    scenes = []

    def generate(scene, config):
        scenes.append(scene)
        return b"test"

    monkeypatch.setattr(operations, "invitation_image", generate)
    assert auth.client.post(path, headers=headers).status_code == 200
    session = login(auth)
    locked, consuming = Event(), Event()

    def synchronize(conn, cursor, statement, parameters, context, many):
        if statement.startswith("UPDATE employee_qr_tokens"):
            locked.set()
            assert consuming.wait(8)
        if "FROM staff_profiles" in statement and "FOR SHARE" in statement:
            consuming.set()

    event.listen(auth.engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(2) as pool:
            issue = pool.submit(auth.client.post, path, headers=headers)
            assert locked.wait(8)
            registration = pool.submit(register, auth, session, scenes[0])
            assert issue.result().status_code == 200
            assert registration.result().json()["data"]["source_status"] == "invalid"
    finally:
        event.remove(auth.engine, "before_cursor_execute", synchronize)

    barrier = Barrier(2)

    def concurrent(scene, config):
        barrier.wait(8)
        return generate(scene, config)

    monkeypatch.setattr(operations, "invitation_image", concurrent)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: auth.client.post(path, headers=headers).status_code, range(2)))
    assert results == [200, 200]
    with Session(auth.engine) as db:
        valid, = [scene for scene in scenes if _source_employee(db, scene)]
        assert valid in scenes[-2:]

    def fail_insert(mapper, connection, target):
        raise RuntimeError("rollback test")

    monkeypatch.setattr(operations, "invitation_image", generate)
    event.listen(EmployeeQrToken, "before_insert", fail_insert)
    try:
        assert auth.client.post(path, headers=headers).status_code == 500
    finally:
        event.remove(EmployeeQrToken, "before_insert", fail_insert)
    with Session(auth.engine) as db:
        assert [scene for scene in scenes if _source_employee(db, scene)] == [valid]
        logs = db.scalars(select(OperationLog).filter_by(actor_account_id=auth.account_id, action="rotate_source")).all()
        assert len(logs) == 4 and all(row.summary == "success" for row in logs)


@pytest.mark.parametrize("version", ["release", "trial", "develop"])
def test_wechat_image_version(version, monkeypatch):
    from app.config import AuthSettings

    settings = AuthSettings(_env_file=None, wechat_app_id="test", wechat_app_secret="fixture")
    assert settings.employee_qr_env_version == "release"
    settings.employee_qr_env_version = version
    calls = []

    class Connection:
        status = 200

        def __init__(self, host, timeout):
            assert host == "api.weixin.qq.com"

        def request(self, method, path, body, headers):
            calls.append((path, json.loads(body)))

        def getresponse(self):
            return self

        def read(self, limit):
            return b'{"access_token":"test"}' if len(calls) == 1 else bytes.fromhex("ffd8ff")

        def close(self):
            pass

    monkeypatch.setattr("app.auth.wechat.HTTPSConnection", Connection)
    invitation_image("test", settings)
    assert calls[1] == ("/wxa/getwxacodeunlimit?access_token=test",
                        {"page": "pages/auth/index", "scene": "test", "env_version": version,
                         "check_path": version == "release"})


@pytest.mark.parametrize("route", ["qr-code", "qr-token/rotate"])
def test_source_access_logs(route):
    path = "/api/v1/staff/me/" + route
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %s",
                               ("local", "POST", path + "?scene=secret", "1.1", 200), None)
    assert DirectoryAccessLogFilter().filter(record)
    assert path in record.getMessage() and "secret" not in record.getMessage()


def test_source_expires_while_waiting_for_staff_lock(auth, wechat, monkeypatch):
    from app.auth import member
    from app.db.models import StaffProfile
    from test_member_registration import source_code

    scene, staff = source_code(auth)
    started = Event()
    clock = datetime.now(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    def observe(conn, cursor, statement, parameters, context, many):
        if "FROM staff_profiles" in statement and "FOR SHARE" in statement:
            started.set()

    def consume():
        with Session(auth.engine) as db:
            return _source_employee(db, scene)

    monkeypatch.setattr(member, "datetime", Clock)
    event.listen(auth.engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(1) as pool, Session(auth.engine) as db:
            db.scalar(select(StaffProfile.id).where(StaffProfile.id == staff).with_for_update())
            future = pool.submit(consume)
            assert started.wait(8)
            clock += timedelta(days=365)
            db.commit()
            assert future.result() is None
    finally:
        event.remove(auth.engine, "before_cursor_execute", observe)


def test_invitation_lifetime_reuse_and_boundary(auth, wechat, monkeypatch):
    from uuid import UUID

    from app.auth import member
    from app.config import AuthSettings
    from app.db.models import CustomerAssignment, Member

    monkeypatch.delenv("EMPLOYEE_QR_TTL_SECONDS", raising=False)
    ttl = AuthSettings(_env_file=None).employee_qr_ttl_seconds
    assert ttl == 2_592_000
    monkeypatch.setattr(app.state.auth_settings, "employee_qr_ttl_seconds", ttl)
    with Session(auth.engine) as db:
        account, staff = add_employee(db)
        other_account, other_staff = add_employee(db)
        db.commit()
    headers = bearer(auth.service.issue(account, "employee", "miniprogram").access_token)
    other = bearer(auth.service.issue(other_account, "employee", "miniprogram").access_token)
    base = "/api/v1/staff/me/"
    scenes = []
    now = datetime.now(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    def generate(scene, settings):
        scenes.append(scene)
        return b"fixture"

    monkeypatch.setattr(operations, "datetime", Clock)
    monkeypatch.setattr(member, "datetime", Clock)
    monkeypatch.setattr(operations, "invitation_image", generate)

    def status(actor):
        return auth.client.get(base + "qr-code", headers=actor).json()["data"]

    def issue(actor):
        result = auth.client.post(base + "qr-token/rotate", headers=actor)
        assert result.status_code == 200
        expiry = datetime.fromisoformat(result.json()["data"]["expires_at"])
        assert expiry == now + timedelta(days=30)
        return scenes[-1], expiry

    def signup(scene, expected_staff):
        wechat["openid"] = "test-" + uuid4().hex
        data = register(auth, login(auth, scene), scene).json()["data"]
        assert data["source_status"] == ("bound" if expected_staff else "invalid")
        with Session(auth.engine) as db:
            mid = UUID(data["id"])
            assert db.get_one(Member, mid).source_employee_id == expected_staff
            rows = db.scalars(select(CustomerAssignment.staff_id).filter_by(member_id=mid)).all()
            assert rows == ([expected_staff] if expected_staff else [])

    assert status(headers)["status"] == "none"
    first, expiry = issue(headers)
    assert status(other)["status"] == "none"
    signup(first, staff)
    now += timedelta(days=1)
    active = status(headers)
    assert active["status"] == "active" and datetime.fromisoformat(active["expires_at"]) == expiry
    assert len(scenes) == 1 and "image" not in active
    signup(first, staff)
    second, _ = issue(other)
    fresh, expiry = issue(headers)
    signup(first, None)
    signup(second, other_staff)
    now = expiry - timedelta(microseconds=1)
    assert status(headers)["status"] == "active"
    signup(fresh, staff)
    now = expiry
    assert status(headers)["status"] == "expired"
    signup(fresh, None)
