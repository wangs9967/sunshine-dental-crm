import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event
from uuid import UUID

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import orders
from app.http import DirectoryAccessLogFilter
from app.db.models import RedemptionCredential
from app.db.models import ExchangeOrder, Member, OperationLog, PointsAccount, PointsRecord, Product, ProductStockRecord, StaffProfile
from test_auth import AuthFixture, add_login_account, assert_error, auth, auth_infrastructure, bearer
from test_permissions import add_employee, add_member, phones
from test_products import create, stock

POST = "/api/v1/exchange-orders"
MINE = "/api/v1/members/me/exchange-orders"
ADMIN = "/api/v1/admin/exchange-orders"


def buyer(auth: AuthFixture):
    with Session(auth.engine) as db:
        mid = add_member(db)
        actor = db.get_one(Member, mid).account_id
        db.add(PointsAccount(member_id=mid, balance=100, total_earned=100))
        db.commit()
    return mid, bearer(auth.service.issue(actor, "member", "miniprogram").access_token)


@pytest.fixture
def sale(auth: AuthFixture, phones: None):
    pid = create(auth, points_price="10")["id"]
    assert stock(auth, pid, 10, "first").status_code == 201
    edit(auth, pid, status="published", per_user_monthly_limit=2)
    return pid, *buyer(auth)


def edit(auth, pid, **values):
    with Session(auth.engine) as db:
        version = db.get_one(Product, UUID(pid)).version
    response = auth.client.patch("/api/v1/admin/products/" + pid, headers=bearer(auth.tokens.access_token),
                                 json={"expected_version": version, **values})
    assert response.status_code == 200, response.text


def post(auth, pid, headers, key="first", quantity=1):
    return auth.client.post(POST, headers={**headers, "Idempotency-Key": key},
                            json={"product_id": pid, "quantity": quantity})


def test_order(auth, sale):
    pid, mid, headers = sale
    other = buyer(auth)[1]
    for qty in (0, -1, True, "1", 1.1):
        assert post(auth, pid, headers, quantity=qty).status_code == 422
    body = {"product_id": pid, "quantity": 2}
    assert auth.client.post(POST, headers=headers, json=body).status_code == 400
    assert post(auth, pid, bearer(auth.tokens.access_token)).status_code == 403
    result = post(auth, pid, headers, quantity=2)
    assert result.status_code == 201, result.text
    data = result.json()["data"]
    oid = UUID(data["id"])
    assert set(data) == {"id", "order_no", "product_id", "product_snapshot", "quantity", "points_cost_total",
                         "status", "created_at", "verified_at"}
    assert data["points_cost_total"] == "20" and data["product_snapshot"]["points_price"] == "10"
    with Session(auth.engine) as db:
        order = db.get_one(ExchangeOrder, oid)
        points = db.scalars(select(PointsRecord).filter_by(exchange_order_id=oid)).one()
        record = db.scalars(select(ProductStockRecord).filter_by(exchange_order_id=oid)).one()
        assert points.member_id == order.member_id == mid and record.product_id == order.product_id
        assert points.request_fingerprint == record.request_fingerprint == order.request_fingerprint
        assert points.idempotency_key == record.idempotency_key == f"exchange:{oid}"
        assert order.idempotency_key == "first"
        assert (points.delta_points, points.balance_after, record.quantity_delta, record.stock_after) == (-20, 80, -2, 8)
        assert db.scalars(select(OperationLog).filter_by(target_id=oid)).one().actor_role == "member"
    assert post(auth, pid, other).status_code == 201
    edit(auth, pid, name="新名称", status="off_shelf", points_price="30")
    assert post(auth, pid, headers, quantity=2).json()["data"] == data
    assert_error(post(auth, pid, headers), 409, "IDEMPOTENCY_CONFLICT")
    assert_error(post(auth, pid, headers, "next"), 409, "PRODUCT_NOT_AVAILABLE")
    assert auth.client.get(f"{POST}/{oid}", headers=headers).json()["data"] == data
    assert auth.client.get(f"{POST}/{oid}", headers=other).status_code == 404
    assert auth.client.get(MINE, headers=headers).json()["data"]["items"] == [data]
    with Session(auth.engine) as db:
        staff, _ = add_employee(db)
        db.commit()
    employee = bearer(auth.service.issue(staff, "employee", "miniprogram").access_token)
    manager = add_login_account(auth.engine, role="manager")[0]
    for path in (ADMIN, f"{ADMIN}/{oid}"):
        for forbidden in (employee, headers):
            assert auth.client.get(path, headers=forbidden).status_code == 403
    for reader in (bearer(auth.tokens.access_token), bearer(auth.service.issue(manager, "manager", "admin_web").access_token)):
        detail = auth.client.get(f"{ADMIN}/{oid}", headers=reader).json()["data"]
        assert detail == dict(data, member_id=str(mid), verified_by_account_id=None)
        params = dict(member_id=str(mid), product_id=pid, order_no=data["order_no"], status="pending", page_size=1)
        params["from"] = data["created_at"]
        page = auth.client.get(ADMIN, headers=reader, params=params).json()["data"]
        assert page["total"] == 1 and page["items"] == [detail]
        for exclusion in ({"page": 2}, {"status": "verified"}, {"from": "2000-01-01T00:00Z", "to": data["created_at"]}):
            assert not auth.client.get(ADMIN, headers=reader, params=params | exclusion).json()["data"]["items"]


@pytest.mark.parametrize("case", ["stock", "limit", "same", "different"])
def test_race(auth, sale, case):
    pid, mid, headers = sale
    second = headers
    if case == "stock":
        second = buyer(auth)[1]
        assert stock(auth, pid, -9, "reduce").status_code == 201
    if case == "limit":
        edit(auth, pid, per_user_monthly_limit=1)
    barrier = Barrier(2)

    def submit(i):
        barrier.wait(timeout=5)
        return post(auth, pid, [headers, second][i], str(i) if case == "limit" else "same",
                    1 + i if case == "different" else 1)

    with ThreadPoolExecutor(2) as pool:
        a, b = sorted(pool.map(submit, range(2)), key=lambda r: r.status_code)
    if case == "same":
        assert (a.status_code, b.status_code) == (200, 201)
        assert a.json()["data"] == b.json()["data"]
    else:
        assert a.status_code == 201
        assert_error(b, 409, {"stock": "STOCK_INSUFFICIENT", "limit": "MONTHLY_LIMIT_EXCEEDED",
                              "different": "IDEMPOTENCY_CONFLICT"}[case])
    with Session(auth.engine) as db:
        assert len(db.scalars(select(ExchangeOrder).filter_by(product_id=UUID(pid))).all()) == 1


def test_limits(auth, sale):
    pid, mid, headers = sale
    edit(auth, pid, points_price=str(2**63 - 1))
    assert_error(post(auth, pid, headers, quantity=2), 409, "POINTS_LIMIT_EXCEEDED")
    assert_error(post(auth, pid, headers), 409, "POINTS_INSUFFICIENT")
    edit(auth, pid, points_price="10")
    assert post(auth, pid, headers, quantity=2).status_code == 201
    edit(auth, pid, per_user_monthly_limit=1)
    assert_error(post(auth, pid, headers, "next"), 409, "MONTHLY_LIMIT_EXCEEDED")
    edit(auth, pid, per_user_monthly_limit=3)
    assert post(auth, pid, headers, "next").status_code == 201
    edit(auth, pid, per_user_monthly_limit=None)
    assert post(auth, pid, headers, "rest", 7).status_code == 201
    assert_error(post(auth, pid, headers, "empty"), 409, "STOCK_INSUFFICIENT")


@pytest.mark.parametrize("rollback", [False, True])
def test_month(auth, sale, monkeypatch, rollback):
    pid, mid, headers = sale
    edit(auth, pid, per_user_monthly_limit=1)
    boundary = datetime(2026, 11, 30, 16, tzinfo=UTC)
    now = boundary - timedelta(microseconds=1)
    monkeypatch.setattr(orders, "order_time", lambda: now)

    def cross_month(db, context):
        nonlocal now
        if any(isinstance(row, OperationLog) for row in db.new):
            now = boundary
            if rollback:
                raise RuntimeError("forced rollback")

    event.listen(Session, "after_flush", cross_month)
    try:
        first = post(auth, pid, headers)
    finally:
        event.remove(Session, "after_flush", cross_month)
    assert now == boundary
    if rollback:
        assert first.status_code == 500
        with Session(auth.engine) as db:
            for table in (ExchangeOrder, PointsRecord, ProductStockRecord, OperationLog):
                query = select(table)
                if table is OperationLog:
                    query = query.where(table.actor_account_id == db.get_one(Member, mid).account_id)
                elif table is ProductStockRecord:
                    query = query.filter_by(product_id=UUID(pid), change_type="exchange")
                else:
                    query = query.filter_by(member_id=mid)
                assert db.scalar(query) is None
            assert db.get_one(Product, UUID(pid)).stock == 10
            account = db.scalars(select(PointsAccount).filter_by(member_id=mid)).one()
            assert (account.balance, account.total_spent) == (100, 0)
        now -= timedelta(microseconds=1)
        first = post(auth, pid, headers)
        now = boundary
    assert first.status_code == 201
    assert post(auth, pid, headers).json()["data"] == first.json()["data"]
    assert post(auth, pid, headers, "dec").status_code == 201
    with Session(auth.engine) as db:
        row = db.scalars(select(ExchangeOrder).filter_by(member_id=mid, idempotency_key="dec")).one()
        row.status, row.verified_by_account_id, row.verified_at = "verified", auth.account_id, now
        db.commit()
    assert auth.client.get(MINE + "?status=verified", headers=headers).json()["data"]["total"] == 1
    assert_error(post(auth, pid, headers, "again"), 409, "MONTHLY_LIMIT_EXCEEDED")
    now = datetime(2026, 12, 31, 16, tzinfo=UTC)
    assert post(auth, pid, headers, "jan").status_code == 201


def test_wait_for_product(auth, sale, monkeypatch):
    pid, mid, headers = sale
    now = datetime(2026, 10, 31, 15, 59, 59, 999999, tzinfo=UTC)
    monkeypatch.setattr(orders, "order_time", lambda: now)
    assert post(auth, pid, headers, quantity=2).status_code == 201
    waiting = Event()

    def intercept(conn, cursor, statement, *args):
        if "FROM products" in statement and "FOR UPDATE" in statement:
            waiting.set()

    with ThreadPoolExecutor(1) as pool, Session(auth.engine) as db:
        db.get_one(Product, UUID(pid), with_for_update=True)
        event.listen(auth.engine, "before_cursor_execute", intercept)
        try:
            future = pool.submit(post, auth, pid, headers, "nov")
            assert waiting.wait(5)
            now += timedelta(microseconds=1)
        finally:
            db.commit()
            event.remove(auth.engine, "before_cursor_execute", intercept)
        assert datetime.fromisoformat(future.result().json()["data"]["created_at"]) == now


def test_unique_conflict_recovers_committed_order(auth, sale, monkeypatch):
    pid, mid, headers = sale
    data = post(auth, pid, headers).json()["data"]
    original = orders.replay
    calls = []

    def miss_first_read(*args):
        calls.append(True)
        return original(*args) if len(calls) > 1 else None

    monkeypatch.setattr(orders, "replay", miss_first_read)
    response = post(auth, pid, headers)
    assert response.status_code == 200 and response.json()["data"] == data
    assert len(calls) == 2
    calls.clear()
    edit(auth, pid, per_user_monthly_limit=None)
    assert_error(post(auth, pid, headers, quantity=2), 409, "IDEMPOTENCY_CONFLICT")
    assert len(calls) == 2
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).filter_by(member_id=mid)).one()
        assert (account.balance, account.total_spent) == (90, 10)
        assert db.get_one(Product, UUID(pid)).stock == 9


@pytest.mark.parametrize(("earned", "spent"), [(89, -1), (100, 11), (100, 2**63 - 1)])
def test_inconsistent_account_blocks_new_exchange_but_allows_replay(auth, sale, earned, spent):
    pid, mid, headers = sale
    first = post(auth, pid, headers)
    assert first.status_code == 201
    oid = UUID(first.json()["data"]["id"])
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).filter_by(member_id=mid)).one()
        account.total_earned, account.total_spent = earned, spent
        db.commit()

    replay = post(auth, pid, headers)
    assert replay.status_code == 200 and replay.json()["data"] == first.json()["data"]
    assert_error(post(auth, pid, headers, "new"), 409, "POINTS_ACCOUNT_INCONSISTENT")
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).filter_by(member_id=mid)).one()
        assert (account.balance, account.total_earned, account.total_spent) == (90, earned, spent)
        assert db.get_one(Product, UUID(pid)).stock == 9
        assert db.scalars(select(ExchangeOrder.id).filter_by(member_id=mid)).one() == oid
        assert db.scalars(select(PointsRecord.exchange_order_id).filter_by(member_id=mid)).one() == oid
        assert db.scalars(select(ProductStockRecord.exchange_order_id).filter_by(
            product_id=UUID(pid), change_type="exchange")).one() == oid
        actor = db.get_one(Member, mid).account_id
        assert db.scalars(select(OperationLog.target_id).filter_by(actor_account_id=actor)).one() == oid


RECORDS = "/api/v1/admin/verifications"


@pytest.mark.parametrize("suffix", ["", "/verify", "/example/verify", "/example/credentials", "/example/verify/"])
def test_exchange_access_log_redacts_query(suffix: str) -> None:
    path = POST + suffix
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %s', (
        "127.0.0.1", "POST", f"{path}?token=fixture-only&source=scan", "1.1", 422,
    ), None)
    assert DirectoryAccessLogFilter().filter(record)
    assert record.getMessage() == f'127.0.0.1 - "POST {path} HTTP/1.1" 422'


def test_credentials(auth, sale, monkeypatch):
    pid, mid, member = sale
    order = post(auth, pid, member).json()["data"]
    oid = order["id"]
    path = f"{POST}/{oid}"
    admin = bearer(auth.tokens.access_token)
    with Session(auth.engine) as db:
        actor, _ = add_employee(db)
        db.commit()
    employee = bearer(auth.service.issue(actor, "employee", "miniprogram").access_token)
    assert auth.client.post(path + "/credentials", headers=buyer(auth)[1]).status_code == 404
    assert auth.client.post(path + "/credentials", headers=employee).status_code == 403
    for denied in (employee, member):
        assert auth.client.get(RECORDS, headers=denied).status_code == 403

    def issue():
        response = auth.client.post(path + "/credentials", headers=member)
        assert response.headers["cache-control"] == "no-store"
        return response.json()["data"]["token"]

    def scan(token, headers=employee, route=POST):
        return auth.client.post(route + "/verify", headers=headers, json={"token": token})

    now = datetime.now(UTC)
    monkeypatch.setattr(orders, "order_time", lambda: now)
    old, token = issue(), issue()
    assert old != token
    assert scan(token, member).status_code == 403
    with Session(auth.engine) as db:
        inactive, profile = add_employee(db)
        db.flush()
        db.get_one(StaffProfile, profile).disabled_at = now
        db.commit()
    denied = bearer(auth.service.issue(inactive, "employee", "miniprogram").access_token)
    assert scan(token, denied).status_code == 401
    assert_error(scan(token, admin, POST + "/" + str(mid)), 409, "CREDENTIAL_INVALID")
    for invalid in ("unknown", old):
        response = scan(invalid)
        assert_error(response, 409, "CREDENTIAL_INVALID")
        assert invalid not in response.text
    malformed = "fixture-only" * 12
    response = scan(malformed, employee, path)
    assert_error(response, 422, "VALIDATION_ERROR")
    assert malformed not in response.text
    now += timedelta(seconds=300)
    assert_error(scan(token), 409, "CREDENTIAL_EXPIRED")
    token = issue()
    now += timedelta(seconds=300, microseconds=-1)
    assert scan(token, employee, path).json()["data"]["verified"]
    assert_error(scan(token, admin), 409, "ORDER_ALREADY_VERIFIED")
    assert_error(auth.client.post(path + "/credentials", headers=member), 409, "ORDER_ALREADY_VERIFIED")
    manager = add_login_account(auth.engine, role="manager")[0]
    reader = bearer(auth.service.issue(manager, "manager", "admin_web").access_token)
    for key, count in (("from", 1), ("to", 0)):
        response = auth.client.get(RECORDS, headers=reader, params={key: now.isoformat(), "verified_by_account_id": actor})
        assert response.json()["data"]["total"] == count
        assert token not in response.text
    with Session(auth.engine) as db:
        row = db.get_one(ExchangeOrder, UUID(oid))
        log = db.scalars(select(OperationLog).filter_by(target_id=row.id, action="verify")).one()
        cred = db.scalars(select(RedemptionCredential).filter_by(consumed_by_account_id=actor)).one()
        assert token not in str(vars(log)) and len(cred.token_hash) == 32
        assert row.verified_at == cred.consumed_at == log.created_at == now
        assert row.verified_by_account_id == log.actor_account_id == actor
        assert row.created_at == datetime.fromisoformat(order["created_at"])
        assert db.get_one(Product, UUID(pid)).stock == 9
        assert db.scalar(select(PointsAccount.balance).filter_by(member_id=mid)) == 90


def test_verification_races_and_rollback(auth, sale):
    pid, _, member = sale
    oid = post(auth, pid, member).json()["data"]["id"]
    path = f"{POST}/{oid}/credentials"

    def issue():
        return auth.client.post(path, headers=member)

    def verify():
        return auth.client.post(POST + "/verify", headers=bearer(auth.tokens.access_token), json={"token": token})

    def race(left, right):
        barrier = Barrier(2)

        def run(fn):
            barrier.wait(timeout=10)
            return fn()

        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(run, (left, right)))

    tokens = [result.json()["data"]["token"] for result in race(issue, issue)]
    with Session(auth.engine) as db:
        digest = db.scalars(select(RedemptionCredential.token_hash).filter_by(
            exchange_order_id=UUID(oid), revoked_at=None)).one()
    token = next(t for t in tokens if orders.sha256(t.encode()).digest() == digest)

    def fail_commit(session):
        session.flush()
        raise RuntimeError("rollback")

    event.listen(Session, "before_commit", fail_commit)
    try:
        assert issue().status_code == verify().status_code == 500
    finally:
        event.remove(Session, "before_commit", fail_commit)
    refresh, scan = race(issue, verify)
    if refresh.status_code == 200:
        assert_error(scan, 409, "CREDENTIAL_INVALID")
        token = refresh.json()["data"]["token"]
    else:
        assert_error(refresh, 409, "ORDER_ALREADY_VERIFIED")
        assert scan.status_code == 200
        oid = post(auth, pid, member, "second").json()["data"]["id"]
        path = f"{POST}/{oid}/credentials"
        token = issue().json()["data"]["token"]
    assert sorted(r.status_code for r in race(verify, verify)) == [200, 409]
    with Session(auth.engine) as db:
        assert db.scalars(select(OperationLog).filter_by(target_id=UUID(oid), action="verify")).one()
