import re
from datetime import UTC, datetime
from hashlib import sha256
from json import dumps
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_serializer, field_validator
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.access_routes import PageNumber, PageSize
from app.auth.routes import Authenticated, Database, MemberSession, PointsView, require_permission
from app.db.models import ConsumptionPointsEvent, Member, OperationLog, PointsAccount, PointsRecord, PointsRequestIdempotency
from app.directory import Page, count_rows
from app.http import APIError, SuccessEnvelope, success

router = APIRouter(prefix="/api/v1/admin/points", tags=["points"])
member_points_router = APIRouter(prefix="/api/v1/members/me", tags=["points"])
PointsWriter = Annotated[Authenticated, Depends(require_permission("R14"))]
PointsReader = Annotated[Authenticated, Depends(require_permission("R11"))]
RecordType = Literal["earn", "spend", "adjust"]
From = Annotated[AwareDatetime | None, Query(alias="from")]
BIGINT_MAX = 2**63 - 1
JSON_SAFE_INTEGER_MAX = 2**53 - 1
REQUEST_KEY_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"
POINTS_WRITE_OPENAPI = {"parameters": [{
    "name": "Idempotency-Key", "in": "header", "required": True,
    "schema": {"type": "string", "pattern": REQUEST_KEY_PATTERN},
}]}
POINTS_WRITE_ERRORS: dict[int | str, dict[str, str]] = {
    400: {"description": "请求 JSON 格式无效或缺少有效的 Idempotency-Key"},
    401: {"description": "登录会话失效"},
    403: {"description": "没有积分写入权限"},
    404: {"description": "积分账户或原消费事件不存在"},
    409: {"description": "幂等、凭据或积分账务冲突"},
}
# Validate explicitly to keep the contract's 400 response for a missing or malformed header.
PointsRequestKey = Annotated[str | None, Header(include_in_schema=False)]
CREDIT_RETRY_CONSTRAINTS = {"uq_points_request_scope", "uq_consumption_points_credit_reference"}
REFUND_RETRY_CONSTRAINTS = {"uq_points_request_scope", "uq_consumption_points_refund_reference"}
PointsReference = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512, pattern=r"^[^\x00]+$"),
]
AmountCents = Annotated[int, Field(strict=True, gt=0, le=JSON_SAFE_INTEGER_MAX)]


class ConsumptionCreditInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    member_id: UUID
    consumption_reference: PointsReference
    amount_cents: AmountCents


class ConsumptionRefundInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refund_reference: PointsReference
    amount_cents: AmountCents


class ConsumptionCreditView(BaseModel):
    id: UUID
    member_id: UUID
    event_type: Literal["credit"] = "credit"
    consumption_reference: str
    amount_cents: AmountCents
    delta_points: str
    points_record_id: UUID | None
    operator_account_id: UUID
    created_at: datetime


class ConsumptionRefundView(BaseModel):
    id: UUID
    member_id: UUID
    event_type: Literal["refund"] = "refund"
    original_credit_id: UUID
    refund_reference: str
    amount_cents: AmountCents
    delta_points: str
    points_record_id: UUID | None
    operator_account_id: UUID
    created_at: datetime


class PointsRecordView(BaseModel):
    model_config = ConfigDict(from_attributes=True, coerce_numbers_to_str=True)

    id: UUID
    member_id: UUID
    delta_points: str
    balance_before: str
    balance_after: str
    record_type: str
    source_type: str
    created_at: datetime

    @field_serializer("created_at")
    def utc_time(self, value: datetime) -> datetime:
        return value.astimezone(UTC)


class AdminPointsRecordView(PointsRecordView):
    reason: str | None
    operator_account_id: UUID | None
    exchange_order_id: UUID | None


class AdminPointsAccountView(PointsView):
    member_name: str
    member_no: str


class AdminPointsRecordListView(AdminPointsRecordView):
    member_name: str
    member_no: str


class PointsAdjustmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    member_id: UUID
    delta_points: Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,19}$")]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]

    @field_validator("delta_points")
    @classmethod
    def check_delta(cls, value: str) -> str:
        delta = int(value)
        if delta == 0 or not -BIGINT_MAX - 1 <= delta <= BIGINT_MAX:
            raise ValueError("积分变动须为有效的非零整数")
        return value


def _page_rows[T](db: Session, query: Select[T], page: int, page_size: int) -> tuple[list[T], int]:
    total = count_rows(db, query)
    return list(db.scalars(query.offset((page - 1) * page_size).limit(page_size))), total


@member_points_router.get("/points-records", response_model=SuccessEnvelope[Page[PointsRecordView]])
def list_member_points_records(
    request: Request, db: Database, session: MemberSession,
    page: PageNumber = 1, page_size: PageSize = 20, record_type: RecordType | None = None,
    direction: Literal["increase", "decrease"] | None = None,
) -> JSONResponse:
    query = select(PointsRecord).join(Member, Member.id == PointsRecord.member_id).where(
        Member.account_id == session.identity.account_id,
    )
    if record_type is not None:
        query = query.where(PointsRecord.record_type == record_type)
    if direction == "increase":
        query = query.where(PointsRecord.delta_points > 0)
    elif direction == "decrease":
        query = query.where(PointsRecord.delta_points < 0)
    rows, total = _page_rows(db, query.order_by(PointsRecord.created_at.desc(), PointsRecord.id.desc()), page, page_size)
    items = [PointsRecordView.model_validate(row) for row in rows]
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


@router.get("/accounts", response_model=SuccessEnvelope[Page[AdminPointsAccountView]])
def list_points_accounts(
    request: Request, db: Database, session: PointsReader,
    page: PageNumber = 1, page_size: PageSize = 20, member_id: UUID | None = None,
) -> JSONResponse:
    query = select(PointsAccount, Member.name, Member.member_no).join(Member, Member.id == PointsAccount.member_id)
    if member_id is not None:
        query = query.where(PointsAccount.member_id == member_id)
    total = count_rows(db, query)
    rows = db.execute(query.order_by(PointsAccount.updated_at.desc(), PointsAccount.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    items = [AdminPointsAccountView(
        member_id=str(row.member_id), balance=str(row.balance), total_earned=str(row.total_earned),
        total_spent=str(row.total_spent), member_name=name, member_no=number,
    ) for row, name, number in rows]
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


@router.get("/records", response_model=SuccessEnvelope[Page[AdminPointsRecordListView]])
def list_points_records(
    request: Request, db: Database, session: PointsReader, page: PageNumber = 1, page_size: PageSize = 20,
    member_id: UUID | None = None, record_type: RecordType | None = None, start: From = None,
    to: AwareDatetime | None = None,
) -> JSONResponse:
    if start is not None and to is not None and start >= to:
        raise APIError(422, "INVALID_TIME_RANGE", "开始时间必须早于结束时间")
    query = select(PointsRecord, Member.name, Member.member_no).join(Member, Member.id == PointsRecord.member_id)
    if member_id is not None:
        query = query.where(PointsRecord.member_id == member_id)
    if record_type is not None:
        query = query.where(PointsRecord.record_type == record_type)
    if start is not None:
        query = query.where(PointsRecord.created_at >= start)
    if to is not None:
        query = query.where(PointsRecord.created_at < to)
    total = count_rows(db, query)
    rows = db.execute(query.order_by(PointsRecord.created_at.desc(), PointsRecord.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    items = [AdminPointsRecordListView(
        **AdminPointsRecordView.model_validate(row).model_dump(), member_name=name, member_no=number,
    ) for row, name, number in rows]
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


@router.get("/consumption-credits", response_model=SuccessEnvelope[Page[ConsumptionCreditView | ConsumptionRefundView]])
def list_consumption_events(
    request: Request, db: Database, session: PointsReader, page: PageNumber = 1, page_size: PageSize = 20,
    member_id: UUID | None = None, original_credit_id: UUID | None = None,
) -> JSONResponse:
    query = select(ConsumptionPointsEvent)
    if member_id is not None:
        query = query.where(ConsumptionPointsEvent.member_id == member_id)
    if original_credit_id is not None:
        query = query.where(or_(
            and_(ConsumptionPointsEvent.event_type == "credit", ConsumptionPointsEvent.id == original_credit_id),
            ConsumptionPointsEvent.original_credit_id == original_credit_id,
        ))
    rows, total = _page_rows(
        db, query.order_by(ConsumptionPointsEvent.created_at.desc(), ConsumptionPointsEvent.id.desc()), page, page_size,
    )
    items: list[ConsumptionCreditView | ConsumptionRefundView] = []
    for row in rows:
        fields = {
            "id": row.id, "member_id": row.member_id, "amount_cents": row.amount_cents,
            "delta_points": str(row.delta_points), "points_record_id": row.points_record_id,
            "operator_account_id": row.operator_account_id, "created_at": row.created_at.astimezone(UTC),
        }
        if row.event_type == "credit":
            items.append(ConsumptionCreditView.model_validate({**fields, "consumption_reference": row.consumption_reference}))
        else:
            items.append(ConsumptionRefundView.model_validate({
                **fields, "refund_reference": row.refund_reference, "original_credit_id": row.original_credit_id,
            }))
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


def _lock_account(db: Session, member_id: UUID) -> PointsAccount | None:
    return db.scalar(select(PointsAccount).where(PointsAccount.member_id == member_id).with_for_update())


def _request_key(key: str | None) -> str:
    if key is None or re.fullmatch(REQUEST_KEY_PATTERN, key) is None:
        raise APIError(400, "INVALID_IDEMPOTENCY_KEY", "请求幂等键缺失或格式无效")
    return key


def _digest(*parts: str | int) -> bytes:
    return sha256(dumps(parts, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).digest()


def _bound_event(
    db: Session, operation: Literal["credit", "refund"], actor_id: UUID, key: str, fingerprint: bytes,
) -> ConsumptionPointsEvent | None:
    binding = db.scalar(select(PointsRequestIdempotency).where(
        PointsRequestIdempotency.operation == operation,
        PointsRequestIdempotency.actor_account_id == actor_id,
        PointsRequestIdempotency.idempotency_key == key,
    ))
    if binding is None:
        return None
    if binding.request_fingerprint != fingerprint:
        action = "入账" if operation == "credit" else "退款"
        raise APIError(409, "IDEMPOTENCY_CONFLICT", f"该请求键已用于不同的{action}内容")
    return db.get_one(ConsumptionPointsEvent, binding.event_id)


def _credit(
    db: Session, body: ConsumptionCreditInput, actor_id: UUID, key: str, fingerprint: bytes, request_id: str,
) -> tuple[ConsumptionPointsEvent, bool]:
    account = _lock_account(db, body.member_id)
    bound = _bound_event(db, "credit", actor_id, key, fingerprint)
    if bound is not None:
        return bound, False

    event = db.scalar(select(ConsumptionPointsEvent).where(
        ConsumptionPointsEvent.event_type == "credit",
        ConsumptionPointsEvent.consumption_reference == body.consumption_reference,
    ))
    created = event is None
    if event is None:
        if account is None:
            raise APIError(404, "NOT_FOUND", "积分账户不存在")
        event = _record_credit(db, account, body, actor_id, fingerprint, request_id)
    elif event.member_id != body.member_id or event.amount_cents != body.amount_cents:
        raise APIError(409, "BUSINESS_REFERENCE_CONFLICT", "该消费凭据已用于不同的入账内容")

    db.add(PointsRequestIdempotency(
        operation="credit", actor_account_id=actor_id, idempotency_key=key,
        request_fingerprint=fingerprint, event_id=event.id,
    ))
    return event, created


def _record_credit(
    db: Session, account: PointsAccount, body: ConsumptionCreditInput, actor_id: UUID,
    fingerprint: bytes, request_id: str,
) -> ConsumptionPointsEvent:
    if account.total_spent < 0 or account.balance != account.total_earned - account.total_spent:
        raise APIError(409, "POINTS_ACCOUNT_INCONSISTENT", "积分账户需核对后再入账")

    delta = body.amount_cents // 10
    now = datetime.now(UTC)
    event_id = uuid4()
    event = ConsumptionPointsEvent(
        id=event_id, event_type="credit", member_id=body.member_id, amount_cents=body.amount_cents,
        delta_points=delta, consumption_reference=body.consumption_reference, operator_account_id=actor_id,
        created_at=now,
    )
    if delta:
        balance_before = account.balance
        total_earned = account.total_earned + delta
        if total_earned > BIGINT_MAX:
            raise APIError(409, "POINTS_LIMIT_EXCEEDED", "累计积分超过可存储范围")
        account.total_earned = total_earned
        account.balance = total_earned - account.total_spent
        account.updated_at = now
        event.points_record_id = uuid4()
        db.add(PointsRecord(
            id=event.points_record_id, member_id=body.member_id, delta_points=delta,
            balance_before=balance_before, balance_after=account.balance,
            record_type="earn", source_type="consumption_credit",
            idempotency_key=f"consumption-credit:{event_id}", request_fingerprint=fingerprint,
            operator_account_id=actor_id, created_at=now,
        ))
        db.flush()

    db.add(event)
    db.flush()
    db.add(OperationLog(
        actor_account_id=actor_id, actor_role="admin", module="points", action="consumption_credit",
        target_type="consumption_points_event", target_id=event.id, summary="success",
        after_data={"delta_points": str(delta)}, request_id=request_id, created_at=now,
    ))
    return event


@router.post("/consumption-credits", status_code=201, response_model=SuccessEnvelope[ConsumptionCreditView],
             responses={**POINTS_WRITE_ERRORS, 200: {"model": SuccessEnvelope[ConsumptionCreditView]}},
             openapi_extra=POINTS_WRITE_OPENAPI)
def create_consumption_credit(
    request: Request, body: ConsumptionCreditInput, db: Database, session: PointsWriter,
    idempotency_key: PointsRequestKey = None,
) -> JSONResponse:
    key = _request_key(idempotency_key)
    fingerprint = _digest(str(body.member_id), body.consumption_reference, body.amount_cents)
    for attempt in range(3):
        try:
            event, created = _credit(
                db, body, session.identity.account_id, key, fingerprint, request.state.request_id,
            )
            view = ConsumptionCreditView(
                id=event.id, member_id=event.member_id, consumption_reference=body.consumption_reference,
                amount_cents=event.amount_cents, delta_points=str(event.delta_points),
                points_record_id=event.points_record_id, operator_account_id=event.operator_account_id,
                created_at=event.created_at.astimezone(UTC),
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint not in CREDIT_RETRY_CONSTRAINTS or attempt == 2:
                raise
        else:
            return success(request, view, status=201 if created else 200)
    raise AssertionError("Credit retry loop did not return or raise")


def _refund(
    db: Session, credit_id: UUID, body: ConsumptionRefundInput, actor_id: UUID,
    key: str, fingerprint: bytes, request_id: str,
) -> tuple[ConsumptionPointsEvent, bool]:
    credit_filter = (ConsumptionPointsEvent.id == credit_id, ConsumptionPointsEvent.event_type == "credit")
    member_id = db.scalar(select(ConsumptionPointsEvent.member_id).where(*credit_filter))
    account = _lock_account(db, member_id) if member_id is not None else None
    bound = _bound_event(db, "refund", actor_id, key, fingerprint)
    if bound is not None:
        return bound, False

    credit = db.scalar(select(ConsumptionPointsEvent).where(*credit_filter))
    if credit is None:
        raise APIError(404, "NOT_FOUND", "原消费积分入账不存在")
    if account is None or account.member_id != credit.member_id:
        raise APIError(404, "NOT_FOUND", "积分账户不存在")

    event = db.scalar(select(ConsumptionPointsEvent).where(
        ConsumptionPointsEvent.event_type == "refund",
        ConsumptionPointsEvent.original_credit_id == credit_id,
        ConsumptionPointsEvent.refund_reference == body.refund_reference,
    ))
    created = event is None
    if event is None:
        event = _record_refund(db, account, credit, body, actor_id, fingerprint, request_id)
    elif event.amount_cents != body.amount_cents:
        raise APIError(409, "BUSINESS_REFERENCE_CONFLICT", "该退款凭据已用于不同的退款金额")

    db.add(PointsRequestIdempotency(
        operation="refund", actor_account_id=actor_id, idempotency_key=key,
        request_fingerprint=fingerprint, event_id=event.id,
    ))
    return event, created


def _record_refund(
    db: Session, account: PointsAccount, credit: ConsumptionPointsEvent, body: ConsumptionRefundInput,
    actor_id: UUID, fingerprint: bytes, request_id: str,
) -> ConsumptionPointsEvent:
    refunded_cents, recorded_delta = db.execute(select(
        func.coalesce(func.sum(ConsumptionPointsEvent.amount_cents), 0),
        func.coalesce(func.sum(ConsumptionPointsEvent.delta_points), 0),
    ).where(
        ConsumptionPointsEvent.event_type == "refund", ConsumptionPointsEvent.original_credit_id == credit.id,
    )).one()
    cumulative_cents = int(refunded_cents) + body.amount_cents
    if cumulative_cents > credit.amount_cents:
        raise APIError(409, "REFUND_AMOUNT_EXCEEDED", "累计退款金额超过原实付金额")

    previously_deducted = -int(recorded_delta)
    deduction = credit.delta_points * cumulative_cents // credit.amount_cents - previously_deducted
    if (not 0 <= deduction <= credit.delta_points - previously_deducted
            or account.total_spent < 0 or account.balance != account.total_earned - account.total_spent):
        raise APIError(409, "POINTS_ACCOUNT_INCONSISTENT", "积分账户或退款记录需核对")
    if deduction > account.balance:
        raise APIError(409, "POINTS_INSUFFICIENT", "积分余额不足，本次退款积分扣回未完成")

    now = datetime.now(UTC)
    event_id = uuid4()
    event = ConsumptionPointsEvent(
        id=event_id, event_type="refund", member_id=account.member_id, original_credit_id=credit.id,
        amount_cents=body.amount_cents, delta_points=-deduction, refund_reference=body.refund_reference,
        operator_account_id=actor_id, created_at=now,
    )
    if deduction:
        balance_before = account.balance
        account.total_spent += deduction
        account.balance = account.total_earned - account.total_spent
        account.updated_at = now
        event.points_record_id = uuid4()
        db.add(PointsRecord(
            id=event.points_record_id, member_id=account.member_id, delta_points=-deduction,
            balance_before=balance_before, balance_after=account.balance,
            record_type="spend", source_type="consumption_refund",
            idempotency_key=f"consumption-refund:{event_id}", request_fingerprint=fingerprint,
            operator_account_id=actor_id, created_at=now,
        ))
        db.flush()

    db.add(event)
    db.flush()
    db.add(OperationLog(
        actor_account_id=actor_id, actor_role="admin", module="points", action="consumption_refund",
        target_type="consumption_points_event", target_id=event.id, summary="success",
        after_data={"delta_points": str(-deduction)}, request_id=request_id, created_at=now,
    ))
    return event


@router.post(
    "/consumption-credits/{id}/refunds", status_code=201, response_model=SuccessEnvelope[ConsumptionRefundView],
    responses={**POINTS_WRITE_ERRORS, 200: {"model": SuccessEnvelope[ConsumptionRefundView]}},
    openapi_extra=POINTS_WRITE_OPENAPI,
)
def create_consumption_refund(
    request: Request, id: UUID, body: ConsumptionRefundInput, db: Database, session: PointsWriter,
    idempotency_key: PointsRequestKey = None,
) -> JSONResponse:
    key = _request_key(idempotency_key)
    fingerprint = _digest(str(id), body.refund_reference, body.amount_cents)
    actor_id, request_id = session.identity.account_id, request.state.request_id
    for attempt in range(3):
        try:
            event, created = _refund(db, id, body, actor_id, key, fingerprint, request_id)
            view = ConsumptionRefundView(
                id=event.id, member_id=event.member_id, original_credit_id=id, refund_reference=body.refund_reference,
                amount_cents=event.amount_cents, delta_points=str(event.delta_points),
                points_record_id=event.points_record_id, operator_account_id=event.operator_account_id,
                created_at=event.created_at.astimezone(UTC),
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint not in REFUND_RETRY_CONSTRAINTS or attempt == 2:
                raise
        except APIError as exc:
            if exc.code == "POINTS_INSUFFICIENT":
                db.rollback()
                db.add(OperationLog(
                    actor_account_id=actor_id, actor_role="admin", module="points", action="consumption_refund",
                    target_type="consumption_points_event", target_id=id, summary=exc.code, request_id=request_id,
                ))
                db.commit()
            raise
        else:
            return success(request, view, status=201 if created else 200)
    raise AssertionError("Refund retry loop did not return or raise")


@router.post(
    "/adjustments", status_code=201, response_model=SuccessEnvelope[AdminPointsRecordView],
    responses={**POINTS_WRITE_ERRORS, 200: {"model": SuccessEnvelope[AdminPointsRecordView]}},
    openapi_extra=POINTS_WRITE_OPENAPI,
)
def adjust_points(
    request: Request, body: PointsAdjustmentInput, db: Database, session: PointsWriter,
    idempotency_key: PointsRequestKey = None,
) -> JSONResponse:
    key = _request_key(idempotency_key)
    actor_id = session.identity.account_id
    stored_key = f"points-adjust:{_digest(str(actor_id), key).hex()}"
    delta = int(body.delta_points)
    fingerprint = _digest(str(body.member_id), delta, body.reason)
    account = _lock_account(db, body.member_id)
    previous = _adjustment_replay(db, stored_key, fingerprint)
    if previous is not None:
        return success(request, previous)
    if account is None:
        raise APIError(404, "NOT_FOUND", "积分账户不存在")
    if account.total_spent < 0 or account.balance != account.total_earned - account.total_spent:
        raise APIError(409, "POINTS_ACCOUNT_INCONSISTENT", "积分账户需核对后再调整")
    balance_before = account.balance
    balance_after = balance_before + delta
    if balance_after < 0:
        raise APIError(409, "POINTS_INSUFFICIENT", "积分余额不足，本次调整未完成")
    total_earned = account.total_earned + max(delta, 0)
    if total_earned > BIGINT_MAX:
        raise APIError(409, "POINTS_LIMIT_EXCEEDED", "累计积分超过可存储范围")

    now = datetime.now(UTC)
    account.total_earned = total_earned
    account.total_spent += max(-delta, 0)
    account.balance = balance_after
    account.updated_at = now
    record = PointsRecord(
        id=uuid4(), member_id=body.member_id, delta_points=delta, balance_before=balance_before,
        balance_after=balance_after, record_type="adjust", source_type="manual_adjustment", reason=body.reason,
        operator_account_id=actor_id, idempotency_key=stored_key, request_fingerprint=fingerprint, created_at=now,
    )
    db.add_all([record, OperationLog(
        actor_account_id=actor_id, actor_role="admin", module="points", action="points_adjustment",
        target_type="points_record", target_id=record.id, summary="success",
        before_data={"balance": str(balance_before)},
        after_data={"balance": str(balance_after), "delta_points": str(delta)},
        request_id=request.state.request_id, created_at=now,
    )])
    view = AdminPointsRecordView.model_validate(record)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != "points_records_idempotency_key_key":
            raise
        previous = _adjustment_replay(db, stored_key, fingerprint)
        if previous is None:
            raise
        return success(request, previous)
    return success(request, view, status=201)


def _adjustment_replay(db: Session, key: str, fingerprint: bytes) -> AdminPointsRecordView | None:
    record = db.scalar(select(PointsRecord).where(PointsRecord.idempotency_key == key))
    if record is None:
        return None
    if record.request_fingerprint != fingerprint:
        raise APIError(409, "IDEMPOTENCY_CONFLICT", "该请求键已用于不同的积分调整内容")
    return AdminPointsRecordView.model_validate(record)
