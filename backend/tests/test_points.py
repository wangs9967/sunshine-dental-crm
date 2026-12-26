from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
from httpx import Response
from sqlalchemy import event, select
from sqlalchemy.engine import Connection, ExecutionContext
from sqlalchemy.orm import Mapper, Session

from app.auth.identity import Channel, Role
from app.db.models import ConsumptionPointsEvent, Member, OperationLog, PointsAccount, PointsRecord, PointsRequestIdempotency
from app.main import app
from test_auth import AuthFixture, assert_error, auth, auth_infrastructure, bearer
from test_permissions import add_employee, add_member, phones

PATH = "/api/v1/admin/points/consumption-credits"
POINTS_ADMIN = "/api/v1/admin/points"


def test_points_writes_document_required_idempotency_header_and_statuses() -> None:
    paths = app.openapi()["paths"]
    for path in (PATH, PATH + "/{id}/refunds", POINTS_ADMIN + "/adjustments"):
        operation = paths[path]["post"]
        headers = [entry for entry in operation["parameters"] if entry["in"] == "header"]
        assert [(entry["name"], entry["required"]) for entry in headers] == [("Idempotency-Key", True)]
        assert {"200", "201", "400", "401", "403", "404", "409", "422"} <= operation["responses"].keys()


def test_consumption_amount_openapi_uses_safe_integers_for_inputs_and_events() -> None:
    schemas = app.openapi()["components"]["schemas"]
    for name in ("ConsumptionCreditInput", "ConsumptionRefundInput", "ConsumptionCreditView", "ConsumptionRefundView"):
        amount = schemas[name]["properties"]["amount_cents"]
        assert (amount["type"], amount["exclusiveMinimum"], amount["maximum"]) == ("integer", 0, 2**53 - 1)


@pytest.fixture
def member(auth: AuthFixture, phones: None) -> UUID:
    with Session(auth.engine) as db:
        member_id = add_member(db)
        db.add(PointsAccount(member_id=member_id, balance=7, total_earned=10, total_spent=3))
        db.commit()
    return member_id


def submit(
    auth: AuthFixture, member_id: UUID, reference: str, key: str | None,
    amount: object = 105, token: str | None = None,
) -> Response:
    headers = bearer(token or auth.tokens.access_token)
    if key is not None:
        headers["Idempotency-Key"] = key
    return auth.client.post(PATH, headers=headers, json={
        "member_id": str(member_id), "consumption_reference": reference, "amount_cents": amount,
    })


def assert_credit_state(auth: AuthFixture, member_id: UUID, delta: int, request_count: int) -> None:
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).where(PointsAccount.member_id == member_id)).one()
        assert (account.balance, account.total_earned, account.total_spent) == (7 + delta, 10 + delta, 3)
        events = db.scalars(select(ConsumptionPointsEvent).where(ConsumptionPointsEvent.member_id == member_id)).all()
        records = db.scalars(select(PointsRecord).where(PointsRecord.member_id == member_id)).all()
        assert len(records) == int(delta > 0)
        assert len(events) == int(request_count > 0)
        if not events:
            return
        credit = events[0]
        assert credit.delta_points == delta
        assert credit.points_record_id == (records[0].id if records else None)
        if records:
            assert (records[0].balance_before, records[0].balance_after, records[0].delta_points) == (7, 7 + delta, delta)
            assert (records[0].record_type, records[0].source_type) == ("earn", "consumption_credit")
        assert len(db.scalars(select(PointsRequestIdempotency).where(
            PointsRequestIdempotency.event_id == credit.id,
        )).all()) == request_count
        audit = db.scalars(select(OperationLog).where(
            OperationLog.target_id == credit.id, OperationLog.action == "consumption_credit",
        )).one()
        assert audit.summary == "success"
        assert audit.actor_account_id == credit.operator_account_id
        assert audit.after_data == {"delta_points": str(delta)}


@pytest.mark.parametrize(("amount", "delta"), [(105, 10), (99, 9), (10, 1), (9, 0)])
def test_consumption_credit_records_integer_points(auth: AuthFixture, member: UUID, amount: int, delta: int) -> None:
    response = submit(auth, member, uuid4().hex, "credit", amount)
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["amount_cents"] == amount
    assert data["delta_points"] == str(delta)
    assert data["event_type"] == "credit"
    assert (data["points_record_id"] is None) == (delta == 0)
    assert response.headers["cache-control"] == "no-store"
    assert_credit_state(auth, member, delta, 1)


def test_request_and_business_replay_bind_new_keys(auth: AuthFixture, member: UUID) -> None:
    reference = uuid4().hex
    first = submit(auth, member, reference, "first")
    assert first.status_code == 201
    for key in ("first", "next", "next"):
        replay = submit(auth, member, reference, key)
        assert replay.status_code == 200
        assert replay.json()["data"] == first.json()["data"]
    assert_error(submit(auth, member, reference, "next", amount=200), 409, "IDEMPOTENCY_CONFLICT")
    assert_error(submit(auth, member, reference, "other", amount=200), 409, "BUSINESS_REFERENCE_CONFLICT")
    assert_credit_state(auth, member, 10, 2)


@pytest.mark.parametrize("key", [None, "contains spaces", "x" * 129])
def test_invalid_request_key(auth: AuthFixture, member: UUID, key: str | None) -> None:
    assert_error(submit(auth, member, uuid4().hex, key), 400, "INVALID_IDEMPOTENCY_KEY")
    assert_credit_state(auth, member, 0, 0)


@pytest.mark.parametrize("amount", [0, True, 10.5, "10", 2**53, 2**63])
def test_amount_must_be_positive_integer_cents(auth: AuthFixture, member: UUID, amount: object) -> None:
    assert_error(submit(auth, member, uuid4().hex, "invalid-amount", amount), 422, "VALIDATION_ERROR")


def test_concurrent_duplicate_same_member(auth: AuthFixture, member: UUID) -> None:
    reference = uuid4().hex
    barrier = Barrier(2)

    def credit(key: str) -> Response:
        barrier.wait(timeout=10)
        return submit(auth, member, reference, key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(credit, ("same-member-1", "same-member-2")))
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json()["data"] == responses[1].json()["data"]
    assert_credit_state(auth, member, 10, 2)


@pytest.mark.parametrize("collision", ["reference", "key"])
def test_concurrent_unique_conflict_rolls_back_losing_member(
    auth: AuthFixture, member: UUID, collision: str,
) -> None:
    with Session(auth.engine) as db:
        other = add_member(db)
        db.add(PointsAccount(member_id=other, balance=7, total_earned=10, total_spent=3))
        db.commit()
    reference = uuid4().hex
    barrier = Barrier(2)

    def before_event_insert(mapper: Mapper[ConsumptionPointsEvent], conn: Connection,
                            credit: ConsumptionPointsEvent) -> None:
        if credit.member_id in (member, other):
            barrier.wait(timeout=10)

    event.listen(ConsumptionPointsEvent, "before_insert", before_event_insert)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, auth, member, reference, "cross-member")
            second = pool.submit(
                submit, auth, other, reference if collision == "reference" else uuid4().hex,
                "other-key" if collision == "reference" else "cross-member",
            )
            responses = [first.result(timeout=20), second.result(timeout=20)]
    finally:
        event.remove(ConsumptionPointsEvent, "before_insert", before_event_insert)

    assert sorted(response.status_code for response in responses) == [201, 409]
    for member_id, response in zip((member, other), responses, strict=True):
        if response.status_code == 201:
            assert_credit_state(auth, member_id, 10, 1)
        else:
            code = "BUSINESS_REFERENCE_CONFLICT" if collision == "reference" else "IDEMPOTENCY_CONFLICT"
            assert_error(response, 409, code)
            assert_credit_state(auth, member_id, 0, 0)


def test_audit_failure_rolls_back_credit_and_key(auth: AuthFixture, member: UUID) -> None:
    reference = uuid4().hex
    with Session(auth.engine) as db:
        original = db.scalars(select(PointsAccount.updated_at).where(PointsAccount.member_id == member)).one()

    def fail_audit(mapper: Mapper[OperationLog], conn: Connection, audit: OperationLog) -> None:
        if audit.action == "consumption_credit":
            raise RuntimeError("simulated audit write failure")

    event.listen(OperationLog, "before_insert", fail_audit)
    try:
        failed = submit(auth, member, reference, "rollback")
    finally:
        event.remove(OperationLog, "before_insert", fail_audit)
    assert_error(failed, 500, "INTERNAL_ERROR")
    assert_credit_state(auth, member, 0, 0)
    with Session(auth.engine) as db:
        assert db.scalars(select(PointsAccount.updated_at).where(PointsAccount.member_id == member)).one() == original
        assert db.scalar(select(PointsRequestIdempotency).where(
            PointsRequestIdempotency.actor_account_id == auth.account_id,
            PointsRequestIdempotency.idempotency_key == "rollback",
        )) is None
        assert db.scalar(select(OperationLog).where(OperationLog.request_id == failed.headers["X-Request-ID"])) is None
    assert submit(auth, member, reference, "rollback").status_code == 201
    assert_credit_state(auth, member, 10, 1)


@pytest.mark.parametrize("role", ["manager", "employee", "member"])
def test_non_admin_cannot_credit_and_denial_is_audited(auth: AuthFixture, member: UUID, role: Role) -> None:
    with Session(auth.engine) as db:
        actor, _ = add_employee(db, "employee" if role == "member" else role)
        if role == "member":
            add_member(db, account_id=actor)
        db.commit()
    channel: Channel = "admin_web" if role == "manager" else "miniprogram"
    token = auth.service.issue(actor, role, channel).access_token
    response = submit(auth, member, uuid4().hex, "forbidden", token=token)
    assert_error(response, 403, "FORBIDDEN")
    assert_credit_state(auth, member, 0, 0)
    with Session(auth.engine) as db:
        audit = db.scalars(select(OperationLog).where(
            OperationLog.request_id == response.headers["X-Request-ID"],
        )).one()
        assert audit.actor_account_id == actor and audit.action == "permission_denied"
        assert audit.after_data == {"permission": "R14", "channel": channel}


@pytest.fixture
def original_credit(auth: AuthFixture, member: UUID) -> UUID:
    response = submit(auth, member, uuid4().hex, "original-credit")
    assert response.status_code == 201
    return UUID(response.json()["data"]["id"])


def refund(
    auth: AuthFixture, credit_id: UUID, reference: str, key: str, amount: int, token: str | None = None,
) -> Response:
    return auth.client.post(
        f"{PATH}/{credit_id}/refunds",
        headers={**bearer(token or auth.tokens.access_token), "Idempotency-Key": key},
        json={"refund_reference": reference, "amount_cents": amount},
    )


def test_safe_integer_amount_round_trips_through_credit_refund_and_events(auth: AuthFixture, member: UUID) -> None:
    amount = 2**53 - 1
    credit = submit(auth, member, "safe-max", "safe-max", amount)
    assert credit.status_code == 201, credit.text
    assert credit.json()["data"]["amount_cents"] == amount
    credit_id = UUID(credit.json()["data"]["id"])
    assert_error(refund(auth, credit_id, "max-refund", "max-refund", amount + 1), 422, "VALIDATION_ERROR")
    refunded = refund(auth, credit_id, "max-refund", "max-refund", amount)
    assert refunded.status_code == 201, refunded.text
    assert refunded.json()["data"]["amount_cents"] == amount

    events = auth.client.get(PATH, headers=bearer(auth.tokens.access_token), params={"member_id": str(member)})
    assert events.status_code == 200, events.text
    assert {row["event_type"]: row["amount_cents"] for row in events.json()["data"]["items"]} == {
        "credit": amount, "refund": amount,
    }


def assert_refund_state(
    auth: AuthFixture, member: UUID, credit_id: UUID, totals: tuple[int, int, int],
    expected: dict[str, tuple[int, int]], key_count: int,
) -> None:
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).where(PointsAccount.member_id == member)).one()
        assert (account.balance, account.total_earned, account.total_spent) == totals
        assert account.balance == account.total_earned - account.total_spent
        refunds = db.scalars(select(ConsumptionPointsEvent).where(
            ConsumptionPointsEvent.original_credit_id == credit_id,
        )).all()
        assert {row.refund_reference: (row.amount_cents, row.delta_points) for row in refunds} == expected
        ids = [row.id for row in refunds]
        bindings = db.scalars(select(PointsRequestIdempotency).where(PointsRequestIdempotency.event_id.in_(ids))).all()
        assert len(bindings) == key_count and all(binding.operation == "refund" for binding in bindings)
        ledger_ids = db.scalars(select(PointsRecord.id).where(
            PointsRecord.member_id == member, PointsRecord.source_type == "consumption_refund",
        )).all()
        assert set(ledger_ids) == {row.points_record_id for row in refunds if row.delta_points}
        for row in refunds:
            audit = db.scalars(select(OperationLog).where(
                OperationLog.target_id == row.id, OperationLog.action == "consumption_refund",
            )).one()
            assert audit.summary == "success" and audit.actor_account_id == row.operator_account_id
            assert audit.after_data == {"delta_points": str(row.delta_points)}
            if row.delta_points:
                record = db.get_one(PointsRecord, row.points_record_id)
                assert record.member_id == member and record.delta_points == row.delta_points
                assert (record.record_type, record.source_type) == ("spend", "consumption_refund")
                assert record.balance_after == record.balance_before + record.delta_points
            else:
                assert row.points_record_id is None


def test_refunds_use_cumulative_rounding_and_take_full_refund_remainder(
    auth: AuthFixture, member: UUID, original_credit: UUID,
) -> None:
    expected: dict[str, tuple[int, int]] = {}
    for index, (delta, deducted) in enumerate([(-3, 3), (-3, 6), (-4, 10)], start=1):
        reference = f"rounding-{index}"
        response = refund(auth, original_credit, reference, reference, 35)
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        assert data["event_type"] == "refund"
        assert data["original_credit_id"] == str(original_credit)
        assert data["delta_points"] == str(delta) and data["points_record_id"] is not None
        expected[reference] = (35, delta)
        assert_refund_state(auth, member, original_credit, (17 - deducted, 20, 3 + deducted), expected, index)


def test_zero_point_refund_counts_toward_limit(auth: AuthFixture, member: UUID, original_credit: UUID) -> None:
    zero = refund(auth, original_credit, "small", "small", 5)
    assert zero.status_code == 201
    assert zero.json()["data"]["points_record_id"] is None
    assert_refund_state(auth, member, original_credit, (17, 20, 3), {"small": (5, 0)}, 1)
    assert_error(refund(auth, original_credit, "rest", "rest", 101), 409, "REFUND_AMOUNT_EXCEEDED")
    remainder = refund(auth, original_credit, "rest", "rest", 100)
    assert remainder.status_code == 201
    assert_refund_state(auth, member, original_credit, (7, 20, 13), {"small": (5, 0), "rest": (100, -10)}, 2)


def test_refund_replay_by_key_and_reference(auth: AuthFixture, member: UUID, original_credit: UUID) -> None:
    first = refund(auth, original_credit, "partial", "original-credit", 35)
    assert first.status_code == 201
    for key in ("original-credit", "alias", "alias"):
        replay = refund(auth, original_credit, "partial", key, 35)
        assert replay.status_code == 200
        assert replay.json()["data"] == first.json()["data"]
    assert_error(refund(auth, original_credit, "partial", "alias", 36), 409, "IDEMPOTENCY_CONFLICT")
    assert_error(refund(auth, original_credit, "partial", "new-key", 36), 409, "BUSINESS_REFERENCE_CONFLICT")
    assert_refund_state(auth, member, original_credit, (14, 20, 6), {"partial": (35, -3)}, 2)
    assert_error(refund(auth, UUID(first.json()["data"]["id"]), "invalid-origin", "invalid-origin", 1),
                 404, "NOT_FOUND")


def test_insufficient_balance_audits_full_rejection_and_allows_same_key_retry(
    auth: AuthFixture, member: UUID, original_credit: UUID,
) -> None:
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).where(PointsAccount.member_id == member)).one()
        db.add(PointsRecord(
            member_id=member, record_type="spend", source_type="test_prior_spend",
            delta_points=-15, balance_before=17, balance_after=2,
            idempotency_key=f"prior-spend:{member}", request_fingerprint=bytes(32),
        ))
        account.balance = 2
        account.total_spent += 15
        db.commit()

    rejected = refund(auth, original_credit, "full", "insufficient", 105)
    assert_error(rejected, 409, "POINTS_INSUFFICIENT")
    assert_refund_state(auth, member, original_credit, (2, 20, 18), {}, 0)
    with Session(auth.engine) as db:
        audit = db.scalars(select(OperationLog).where(OperationLog.request_id == rejected.headers["X-Request-ID"])).one()
        assert audit.actor_account_id == auth.account_id and audit.action == "consumption_refund"
        assert audit.summary == "POINTS_INSUFFICIENT" and audit.target_id == original_credit
        assert audit.before_data is None and audit.after_data is None
        assert db.scalar(select(PointsRequestIdempotency).where(
            PointsRequestIdempotency.actor_account_id == auth.account_id,
            PointsRequestIdempotency.idempotency_key == "insufficient",
        )) is None
    assert submit(auth, member, uuid4().hex, "replenish", 100).status_code == 201
    assert refund(auth, original_credit, "full", "insufficient", 105).status_code == 201
    assert_refund_state(auth, member, original_credit, (2, 30, 28), {"full": (105, -10)}, 1)


@pytest.mark.parametrize("same_reference", [False, True])
def test_concurrent_refunds_use_committed_totals(
    auth: AuthFixture, member: UUID, original_credit: UUID, same_reference: bool,
) -> None:
    barrier = Barrier(2)

    def apply(index: int) -> Response:
        barrier.wait(timeout=10)
        return refund(auth, original_credit, f"refund-{0 if same_reference else index}", f"key-{index}", 70)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(apply, (0, 1)))
    assert sorted(response.status_code for response in responses) == ([200, 201] if same_reference else [201, 409])
    if same_reference:
        assert responses[0].json()["data"] == responses[1].json()["data"]
    else:
        assert_error(next(response for response in responses if response.status_code == 409),
                     409, "REFUND_AMOUNT_EXCEEDED")
    created = next(response for response in responses if response.status_code == 201).json()["data"]
    assert_refund_state(auth, member, original_credit, (11, 20, 9),
                        {created["refund_reference"]: (70, -6)}, 2 if same_reference else 1)


def test_credit_waits_for_refund_account_lock(auth: AuthFixture, member: UUID, original_credit: UUID) -> None:
    refund_paused, credit_attempted, release_refund = Event(), Event(), Event()

    def pause_refund(mapper: Mapper[ConsumptionPointsEvent], conn: Connection, row: ConsumptionPointsEvent) -> None:
        if row.event_type == "refund" and row.original_credit_id == original_credit:
            refund_paused.set()
            assert release_refund.wait(timeout=10)

    def observe_account_lock(
        conn: Connection, cursor: object, statement: str, parameters: object,
        context: ExecutionContext, executemany: bool,
    ) -> None:
        if refund_paused.is_set() and "points_accounts" in statement and "FOR UPDATE" in statement:
            credit_attempted.set()

    event.listen(ConsumptionPointsEvent, "before_insert", pause_refund)
    event.listen(auth.engine, "before_cursor_execute", observe_account_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending_refund = pool.submit(refund, auth, original_credit, "mixed-refund", "mixed-refund", 35)
            try:
                assert refund_paused.wait(timeout=10)
                pending_credit = pool.submit(submit, auth, member, uuid4().hex, "mixed-credit", 50)
                assert credit_attempted.wait(timeout=10)
                assert not pending_credit.done()
            finally:
                release_refund.set()
            assert pending_refund.result(timeout=15).status_code == 201
            assert pending_credit.result(timeout=15).status_code == 201
    finally:
        event.remove(ConsumptionPointsEvent, "before_insert", pause_refund)
        event.remove(auth.engine, "before_cursor_execute", observe_account_lock)

    assert_refund_state(auth, member, original_credit, (19, 25, 6), {"mixed-refund": (35, -3)}, 1)
    with Session(auth.engine) as db:
        record = db.scalars(select(PointsRecord).where(
            PointsRecord.member_id == member, PointsRecord.source_type == "consumption_credit",
            PointsRecord.delta_points == 5,
        )).one()
        assert (record.balance_before, record.balance_after) == (14, 19)


def test_refund_audit_failure_rolls_back_all_writes(auth: AuthFixture, member: UUID, original_credit: UUID) -> None:
    def fail_audit(mapper: Mapper[OperationLog], conn: Connection, audit: OperationLog) -> None:
        if audit.action == "consumption_refund" and audit.summary == "success":
            raise RuntimeError("simulated refund audit write failure")

    event.listen(OperationLog, "before_insert", fail_audit)
    try:
        failed = refund(auth, original_credit, "rollback", "refund-rollback", 35)
    finally:
        event.remove(OperationLog, "before_insert", fail_audit)
    assert_error(failed, 500, "INTERNAL_ERROR")
    assert_refund_state(auth, member, original_credit, (17, 20, 3), {}, 0)
    with Session(auth.engine) as db:
        assert db.scalar(select(PointsRequestIdempotency).where(
            PointsRequestIdempotency.actor_account_id == auth.account_id,
            PointsRequestIdempotency.idempotency_key == "refund-rollback",
        )) is None
        assert db.scalar(select(OperationLog).where(OperationLog.request_id == failed.headers["X-Request-ID"])) is None
    assert refund(auth, original_credit, "rollback", "refund-rollback", 35).status_code == 201
    assert_refund_state(auth, member, original_credit, (14, 20, 6), {"rollback": (35, -3)}, 1)


@pytest.mark.parametrize("role", ["manager", "employee", "member"])
def test_non_admin_cannot_refund(auth: AuthFixture, member: UUID, original_credit: UUID, role: Role) -> None:
    with Session(auth.engine) as db:
        actor, _ = add_employee(db, "employee" if role == "member" else role)
        if role == "member":
            add_member(db, account_id=actor)
        db.commit()
    channel: Channel = "admin_web" if role == "manager" else "miniprogram"
    denied = refund(auth, original_credit, "forbidden", "forbidden", 35, auth.service.issue(actor, role, channel).access_token)
    assert_error(denied, 403, "FORBIDDEN")
    assert_refund_state(auth, member, original_credit, (17, 20, 3), {}, 0)


def adjust(auth: AuthFixture, member_id: UUID, delta: str, key: str, reason: str = "补登积分",
           token: str | None = None) -> Response:
    return auth.client.post(
        f"{POINTS_ADMIN}/adjustments",
        headers={**bearer(token or auth.tokens.access_token), "Idempotency-Key": key},
        json={"member_id": str(member_id), "delta_points": delta, "reason": reason},
    )


def test_member_points_records_respect_owner_filter_and_pagination(
    auth: AuthFixture, member: UUID, original_credit: UUID,
) -> None:
    with Session(auth.engine) as db:
        account_id = db.get_one(Member, member).account_id
        other = add_member(db)
        db.add(PointsAccount(member_id=other))
        db.commit()
    assert adjust(auth, member, "5", "mine").status_code == 201
    assert adjust(auth, other, "8", "other").status_code == 201
    headers = bearer(auth.service.issue(account_id, "member", "miniprogram").access_token)
    path = "/api/v1/members/me/points-records"
    listed = auth.client.get(path, headers=headers, params={"member_id": str(other), "page_size": 1})
    assert listed.status_code == 200
    page = listed.json()["data"]
    assert page["total"] == 2 and len(page["items"]) == 1 and page["items"][0]["member_id"] == str(member)
    assert {"reason", "operator_account_id", "exchange_order_id", "request_fingerprint"}.isdisjoint(page["items"][0])
    filtered = auth.client.get(path, headers=headers, params={"record_type": "earn"}).json()["data"]
    assert filtered["total"] == 1 and filtered["items"][0]["delta_points"] == "10"
    increases = auth.client.get(path, headers=headers, params={"direction": "increase"}).json()["data"]
    assert increases["total"] == 2
    assert adjust(auth, member, "-2", "decrease-own").status_code == 201
    decreases = auth.client.get(path, headers=headers, params={"direction": "decrease"}).json()["data"]
    assert decreases["total"] == 1 and decreases["items"][0]["delta_points"] == "-2"


@pytest.mark.parametrize("role", ["admin", "manager", "employee", "member"])
def test_points_admin_query_and_adjust_permissions(auth: AuthFixture, member: UUID, role: Role) -> None:
    with Session(auth.engine) as db:
        actor, _ = add_employee(db, "employee" if role == "member" else role)
        if role == "member":
            add_member(db, account_id=actor)
        db.commit()
    channel: Channel = "admin_web" if role in ("admin", "manager") else "miniprogram"
    token = auth.service.issue(actor, role, channel).access_token
    for path in ("accounts", "records", "consumption-credits"):
        response = auth.client.get(f"{POINTS_ADMIN}/{path}", headers=bearer(token), params={"member_id": str(member)})
        if role in ("admin", "manager"):
            assert response.status_code == 200, response.text
        else:
            assert_error(response, 403, "FORBIDDEN")
    response = adjust(auth, member, "2", "role-check", token=token)
    if role == "admin":
        assert response.status_code == 201
    else:
        assert_error(response, 403, "FORBIDDEN")
        with Session(auth.engine) as db:
            audit = db.scalars(select(OperationLog).where(
                OperationLog.request_id == response.headers["X-Request-ID"],
            )).one()
            assert audit.action == "permission_denied" and audit.actor_account_id == actor


def test_admin_queries_return_zero_point_events_and_filter_their_original_credit(
    auth: AuthFixture, member: UUID, original_credit: UUID,
) -> None:
    empty_credit = submit(auth, member, uuid4().hex, "zero-credit", 9)
    assert empty_credit.status_code == 201
    credit_id = UUID(empty_credit.json()["data"]["id"])
    assert refund(auth, credit_id, "zero-refund", "zero-refund", 9).status_code == 201
    headers = bearer(auth.tokens.access_token)
    page = auth.client.get(f"{POINTS_ADMIN}/consumption-credits", headers=headers, params={
        "original_credit_id": str(credit_id), "member_id": str(member),
    }).json()["data"]
    assert page["total"] == 2
    assert {row["event_type"] for row in page["items"]} == {"credit", "refund"}
    assert all(row["delta_points"] == "0" and row["points_record_id"] is None for row in page["items"])
    accounts = auth.client.get(f"{POINTS_ADMIN}/accounts", headers=headers,
                               params={"member_id": str(member)}).json()["data"]
    assert len(accounts["items"]) == 1
    account = accounts["items"][0]
    assert (account["member_id"], account["balance"], account["total_earned"], account["total_spent"]) == (
        str(member), "17", "20", "3",
    )
    assert account["member_name"] and account["member_no"]
    records = auth.client.get(f"{POINTS_ADMIN}/records", headers=headers,
                              params={"member_id": str(member)}).json()["data"]
    assert records["total"] == 1
    at = records["items"][0]["created_at"]
    bounded = auth.client.get(f"{POINTS_ADMIN}/records", headers=headers,
                              params={"member_id": str(member), "record_type": "earn", "from": at}).json()["data"]
    assert bounded["total"] == 1
    before = auth.client.get(f"{POINTS_ADMIN}/records", headers=headers,
                             params={"member_id": str(member), "to": at}).json()["data"]
    assert before["total"] == 0


def test_adjustment_updates_ledger_totals_and_audit_and_replays(auth: AuthFixture, member: UUID) -> None:
    assert_error(adjust(auth, member, "3", "blank", "  "), 422, "VALIDATION_ERROR")
    assert_error(adjust(auth, member, "0", "zero"), 422, "VALIDATION_ERROR")
    first = adjust(auth, member, "5", "add", " 补登积分 ")
    assert first.status_code == 201, first.text
    replay = adjust(auth, member, "05", "add")
    assert replay.status_code == 200 and replay.json()["data"] == first.json()["data"]
    assert_error(adjust(auth, member, "6", "add"), 409, "IDEMPOTENCY_CONFLICT")
    assert_error(adjust(auth, member, "5", "add", "不同原因"), 409, "IDEMPOTENCY_CONFLICT")
    assert_error(adjust(auth, member, "-13", "subtract"), 409, "POINTS_INSUFFICIENT")
    second = adjust(auth, member, "-12", "subtract")
    assert second.status_code == 201
    assert second.json()["data"]["balance_after"] == "0"
    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).where(PointsAccount.member_id == member)).one()
        assert (account.balance, account.total_earned, account.total_spent) == (0, 15, 15)
        records = db.scalars(select(PointsRecord).where(PointsRecord.member_id == member)).all()
        assert {row.delta_points for row in records} == {5, -12}
        for record in records:
            assert record.record_type == "adjust" and record.reason == "补登积分"
            audit = db.scalars(select(OperationLog).where(OperationLog.target_id == record.id)).one()
            assert audit.actor_account_id == auth.account_id and audit.action == "points_adjustment"
            assert audit.before_data == {"balance": str(record.balance_before)}
            assert audit.after_data == {"balance": str(record.balance_after), "delta_points": str(record.delta_points)}


def test_adjustment_audit_failure_rolls_back_and_leaves_key_reusable(auth: AuthFixture, member: UUID) -> None:
    def fail_audit(mapper: Mapper[OperationLog], conn: Connection, log: OperationLog) -> None:
        if log.action == "points_adjustment":
            raise RuntimeError("simulated adjustment audit failure")

    event.listen(OperationLog, "before_insert", fail_audit)
    try:
        failed = adjust(auth, member, "5", "adjust-rollback")
    finally:
        event.remove(OperationLog, "before_insert", fail_audit)
    assert_error(failed, 500, "INTERNAL_ERROR")
    assert_credit_state(auth, member, 0, 0)
    assert adjust(auth, member, "5", "adjust-rollback").status_code == 201


def test_mixed_points_operations_reconcile_account_ledger_events_and_audit(auth: AuthFixture, member: UUID) -> None:
    credit = submit(auth, member, "mixed-credit", "mixed-credit", 105)
    assert credit.status_code == 201, credit.text
    credit_id = UUID(credit.json()["data"]["id"])
    responses = [
        credit,
        adjust(auth, member, "-16", "mixed-subtract"),
        refund(auth, credit_id, "mixed-zero", "mixed-zero", 1),
    ]
    rejected = refund(auth, credit_id, "mixed-final", "mixed-final", 104)
    assert_error(rejected, 409, "POINTS_INSUFFICIENT")
    responses.extend([
        adjust(auth, member, "12", "mixed-add"),
        refund(auth, credit_id, "mixed-final", "mixed-final", 104),
    ])
    assert all(response.status_code == 201 for response in responses), [response.text for response in responses]
    replay = refund(auth, credit_id, "mixed-final", "mixed-final-alias", 104)
    assert replay.status_code == 200 and replay.json()["data"] == responses[-1].json()["data"]

    with Session(auth.engine) as db:
        account = db.scalars(select(PointsAccount).where(PointsAccount.member_id == member)).one()
        records = db.scalars(select(PointsRecord).where(PointsRecord.member_id == member)
                             .order_by(PointsRecord.created_at)).all()
        assert [(row.balance_before, row.delta_points, row.balance_after) for row in records] == [
            (7, 10, 17), (17, -16, 1), (1, 12, 13), (13, -10, 3),
        ]
        assert account.total_earned == 10 + sum(row.delta_points for row in records if row.delta_points > 0)
        assert account.total_spent == 3 - sum(row.delta_points for row in records if row.delta_points < 0)
        assert account.balance == account.total_earned - account.total_spent == records[-1].balance_after
        events = db.scalars(select(ConsumptionPointsEvent).where(ConsumptionPointsEvent.member_id == member)
                            .order_by(ConsumptionPointsEvent.created_at)).all()
        assert [(row.amount_cents, row.delta_points, row.points_record_id) for row in events] == [
            (105, 10, records[0].id), (1, 0, None), (104, -10, records[-1].id),
        ]
        assert all(row.original_credit_id == credit_id for row in events[1:])
        keys = db.scalars(select(PointsRequestIdempotency).where(
            PointsRequestIdempotency.event_id.in_([row.id for row in events]),
        )).all()
        assert {(row.idempotency_key, row.event_id) for row in keys} == {
            ("mixed-credit", credit_id), ("mixed-zero", events[1].id),
            ("mixed-final", events[-1].id), ("mixed-final-alias", events[-1].id),
        }
        audits = db.scalars(select(OperationLog).where(
            OperationLog.target_id.in_([event.id for event in events] + [record.id for record in records]),
            OperationLog.module == "points",
        )).all()
        by_request = {audit.request_id: audit for audit in audits}
        assert len(audits) == len(by_request) == 6
        for response, (action, delta) in zip(responses, [
            ("consumption_credit", "10"), ("points_adjustment", "-16"), ("consumption_refund", "0"),
            ("points_adjustment", "12"), ("consumption_refund", "-10"),
        ], strict=True):
            audit = by_request[response.headers["X-Request-ID"]]
            assert audit.actor_account_id == auth.account_id and audit.actor_role == "admin"
            assert audit.action == action and audit.summary == "success"
            assert audit.target_id == UUID(response.json()["data"]["id"])
            assert audit.after_data is not None and audit.after_data["delta_points"] == delta
        denial = by_request[rejected.headers["X-Request-ID"]]
        assert denial.summary == "POINTS_INSUFFICIENT" and denial.target_id == credit_id
        assert denial.before_data is None and denial.after_data is None


def test_concurrent_adjustment_and_refund_serialize_on_account(auth: AuthFixture, member: UUID,
                                                            original_credit: UUID) -> None:
    barrier = Barrier(3)

    def deduct() -> Response:
        barrier.wait(timeout=10)
        return adjust(auth, member, "-10", "concurrent-adjustment")

    def reverse() -> Response:
        barrier.wait(timeout=10)
        return refund(auth, original_credit, "concurrent-refund", "concurrent-refund", 105)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = [pool.submit(deduct), pool.submit(deduct), pool.submit(reverse)]
        adjusted, replay, refunded = [result.result(timeout=15) for result in results]
    if refunded.status_code == 201:
        assert all(response.status_code == 409 for response in (adjusted, replay))
        expected = {"concurrent-refund": (105, -10)}
    else:
        assert_error(refunded, 409, "POINTS_INSUFFICIENT")
        assert sorted(response.status_code for response in (adjusted, replay)) == [200, 201]
        expected = {}
    assert_refund_state(auth, member, original_credit, (7, 20, 13), expected, len(expected))
