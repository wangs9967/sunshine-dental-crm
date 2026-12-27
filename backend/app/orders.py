import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.access_routes import AdminMemberSession, OrderView, PageNumber, PageSize, SearchText
from app.auth.routes import Authenticated, Database, MemberSession, Settings, require_permission
from app.db.models import ExchangeOrder, Member, OperationLog, PointsRecord, ProductStockRecord
from app.db.models import RedemptionCredential
from app.directory import Page, count_rows
from app.http import APIError, SuccessEnvelope, success
from app.points import BIGINT_MAX, POINTS_WRITE_OPENAPI, From, _digest, _lock_account, _request_key
from app.products import find_product

router = APIRouter(prefix="/api/v1", tags=["exchange-orders"])
ExchangeSession = Annotated[Authenticated, Depends(require_permission("R4"))]
Status = Literal["pending", "verified"]


class OrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: UUID
    quantity: int = Field(strict=True, gt=0, le=2**31 - 1)


class AdminOrderView(OrderView):
    member_id: UUID
    verified_by_account_id: UUID | None


def member_for(db: Session, actor: UUID) -> UUID:
    member = db.scalar(select(Member.id).where(Member.account_id == actor))
    if member is None:
        raise APIError(404, "NOT_FOUND", "会员不存在")
    return member


def replay(db: Session, member: UUID, key: str, fingerprint: bytes) -> OrderView | None:
    row = db.scalar(select(ExchangeOrder).filter_by(member_id=member, idempotency_key=key))
    if row is None:
        return None
    if row.request_fingerprint != fingerprint:
        raise APIError(409, "IDEMPOTENCY_CONFLICT", "该请求编号已用于其他兑换")
    return OrderView.model_validate(row)


def order_time() -> datetime:
    return datetime.now(UTC)


def check_limit(db: Session, member: UUID, body: OrderInput, limit: int, now: datetime, zone: str) -> None:
    start = now.astimezone(ZoneInfo(zone)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
    used = db.scalar(select(func.sum(ExchangeOrder.quantity)).where(
        ExchangeOrder.member_id == member, ExchangeOrder.product_id == body.product_id,
        ExchangeOrder.status.in_(("pending", "verified")),
        ExchangeOrder.created_at >= start.astimezone(UTC), ExchangeOrder.created_at < end.astimezone(UTC),
    )) or 0
    if used + body.quantity > limit:
        raise APIError(409, "MONTHLY_LIMIT_EXCEEDED", f"本月剩余可兑换 {max(0, limit - used)} 件")


@router.post("/exchange-orders", status_code=201, response_model=SuccessEnvelope[OrderView],
             responses={200: {"model": SuccessEnvelope[OrderView]}}, openapi_extra=POINTS_WRITE_OPENAPI)
def create_order(request: Request, body: OrderInput, db: Database, session: ExchangeSession, settings: Settings,
                 idempotency_key: Annotated[str | None, Header(include_in_schema=False)] = None) -> JSONResponse:
    actor = session.identity.account_id
    member = member_for(db, actor)
    key = _request_key(idempotency_key)
    qty = body.quantity
    fingerprint = _digest(str(body.product_id), qty)
    account = _lock_account(db, member)
    if account is None:
        raise APIError(404, "NOT_FOUND", "积分账户不存在")
    if prior := replay(db, member, key, fingerprint):
        return success(request, prior)

    if account.total_spent < 0 or account.balance != account.total_earned - account.total_spent:
        raise APIError(409, "POINTS_ACCOUNT_INCONSISTENT", "积分账户需核对后再兑换")

    product = find_product(db, body.product_id, lock=True)
    now = order_time()
    if product.status != "published":
        raise APIError(409, "PRODUCT_NOT_AVAILABLE", "商品已下架")
    if product.stock < qty:
        raise APIError(409, "STOCK_INSUFFICIENT", "商品库存不足")
    cost = product.points_price * qty
    if cost > BIGINT_MAX:
        raise APIError(409, "POINTS_LIMIT_EXCEEDED", "兑换积分超出范围，请减少数量")
    if account.balance < cost:
        raise APIError(409, "POINTS_INSUFFICIENT", "当前积分不足")
    if product.per_user_monthly_limit is not None:
        check_limit(db, member, body, product.per_user_monthly_limit, now, settings.business_timezone)

    oid = uuid4()
    order = ExchangeOrder(
        id=oid, order_no=oid.hex.upper(), member_id=member, product_id=product.id,
        product_snapshot={"name": product.name, "category": product.category,
                          "cover_image_key": product.cover_image_key, "points_price": str(product.points_price)},
        quantity=qty, points_cost_total=cost, status="pending", created_at=now, updated_at=now,
        idempotency_key=key, request_fingerprint=fingerprint,
    )
    try:
        db.add(order)
        db.flush()
        balance, stock = account.balance, product.stock
        account.balance -= cost
        account.total_spent += cost
        product.stock -= qty
        account.updated_at = product.updated_at = now
        ledger_key = f"exchange:{oid}"
        db.add_all([
            PointsRecord(member_id=member, record_type="spend", source_type="exchange",
                         delta_points=-cost, balance_before=balance, balance_after=account.balance,
                         exchange_order_id=oid, idempotency_key=ledger_key, request_fingerprint=fingerprint,
                         operator_account_id=actor, created_at=now),
            ProductStockRecord(product_id=product.id, change_type="exchange", quantity_delta=-qty,
                               stock_before=stock, stock_after=product.stock, exchange_order_id=oid,
                               idempotency_key=ledger_key, request_fingerprint=fingerprint,
                               operator_account_id=actor, created_at=now),
            OperationLog(actor_account_id=actor, actor_role="member", module="exchange_orders", action="create",
                         target_type="exchange_order", target_id=oid, summary="success", created_at=now,
                         request_id=request.state.request_id, before_data={"stock": stock, "balance": str(balance)},
                         after_data={"stock": product.stock, "balance": str(account.balance)}),
        ])
        result = OrderView.model_validate(order)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint != "exchange_orders_member_id_idempotency_key_key":
            raise
        prior = replay(db, member, key, fingerprint)
        if prior is None:
            raise
        return success(request, prior)
    return success(request, result, status=201)


def order_page[T: OrderView](request: Request, db: Session, view: type[T], page: int, page_size: int,
                             status: Status | None, member: UUID | None, product: UUID | None = None,
                             number: str = "", start: datetime | None = None, to: datetime | None = None,
                             *, verified: bool = False, operator: UUID | None = None) -> JSONResponse:
    if start and to and start >= to:
        raise APIError(422, "INVALID_TIME_RANGE", "开始时间必须早于结束时间")
    query = select(ExchangeOrder)
    if member:
        query = query.where(ExchangeOrder.member_id == member)
    if status:
        query = query.where(ExchangeOrder.status == status)
    if product:
        query = query.where(ExchangeOrder.product_id == product)
    if number:
        query = query.where(ExchangeOrder.order_no == number)
    timestamp = ExchangeOrder.verified_at if verified else ExchangeOrder.created_at
    if operator:
        query = query.where(ExchangeOrder.verified_by_account_id == operator)
    if start:
        query = query.where(timestamp >= start)
    if to:
        query = query.where(timestamp < to)
    total = count_rows(db, query)
    rows = db.scalars(query.order_by(timestamp.desc(), ExchangeOrder.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    return success(request, Page(items=[view.model_validate(row) for row in rows],
                                 total=total, page=page, page_size=page_size))


@router.get("/members/me/exchange-orders", response_model=SuccessEnvelope[Page[OrderView]])
def mine(request: Request, db: Database, session: MemberSession, status: Status | None = None,
         page: PageNumber = 1, page_size: PageSize = 20) -> JSONResponse:
    return order_page(request, db, OrderView, page, page_size, status, member_for(db, session.identity.account_id))


@router.get("/admin/exchange-orders", response_model=SuccessEnvelope[Page[AdminOrderView]])
def orders(request: Request, db: Database, session: AdminMemberSession, status: Status | None = None,
           page: PageNumber = 1, page_size: PageSize = 20, member_id: UUID | None = None,
           product_id: UUID | None = None, order_no: SearchText = "", start: From = None,
           to: AwareDatetime | None = None) -> JSONResponse:
    return order_page(request, db, AdminOrderView, page, page_size, status, member_id, product_id, order_no, start, to)


@router.get("/admin/exchange-orders/{id}", response_model=SuccessEnvelope[AdminOrderView])
def admin_detail(request: Request, id: UUID, db: Database, session: AdminMemberSession) -> JSONResponse:
    row = db.get(ExchangeOrder, id)
    if row is None:
        raise APIError(404, "NOT_FOUND", "订单不存在")
    return success(request, AdminOrderView.model_validate(row))


@router.get("/admin/verifications", response_model=SuccessEnvelope[Page[AdminOrderView]])
def verifications(request: Request, db: Database, session: AdminMemberSession,
                  page: PageNumber = 1, page_size: PageSize = 20, verified_by_account_id: UUID | None = None,
                  start: From = None, to: AwareDatetime | None = None) -> JSONResponse:
    return order_page(request, db, AdminOrderView, page, page_size, "verified", None,
                      start=start, to=to, verified=True, operator=verified_by_account_id)


class CredentialView(BaseModel):
    order_id: UUID
    token: str
    issued_at: datetime
    expires_at: datetime


class Scan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=128, repr=False)


class Verification(BaseModel):
    verified: bool
    verified_at: datetime


VerifySession = Annotated[Authenticated, Depends(require_permission("R10"))]


def lock_pending(db: Session, oid: UUID, member: UUID | None = None) -> ExchangeOrder:
    query = select(ExchangeOrder).where(ExchangeOrder.id == oid)
    if member is not None:
        query = query.where(ExchangeOrder.member_id == member)
    order = db.scalar(query.with_for_update())
    if order is None:
        raise APIError(404, "NOT_FOUND", "订单不存在")
    if order.status == "verified":
        raise APIError(409, "ORDER_ALREADY_VERIFIED", "订单已核销，请勿重复领取")
    return order


@router.post("/exchange-orders/{id}/credentials", response_model=SuccessEnvelope[CredentialView])
def issue(request: Request, id: UUID, db: Database, session: ExchangeSession) -> JSONResponse:
    order = lock_pending(db, id, member_for(db, session.identity.account_id))
    old = db.scalar(select(RedemptionCredential).filter_by(
        exchange_order_id=order.id, revoked_at=None, consumed_at=None).with_for_update())
    now = order_time()
    if old:
        old.revoked_at = max(now, old.issued_at)
        db.flush()
    token = secrets.token_urlsafe(32)
    expires = now + timedelta(seconds=300)
    db.add(RedemptionCredential(exchange_order_id=id, token_hash=sha256(token.encode()).digest(),
                                issued_at=now, expires_at=expires))
    db.commit()
    return success(request, CredentialView(order_id=id, token=token, issued_at=now, expires_at=expires))


def redeem(request: Request, db: Session, session: Authenticated, body: Scan, expected: UUID | None) -> JSONResponse:
    digest = sha256(body.token.encode()).digest()
    invalid = APIError(409, "CREDENTIAL_INVALID", "凭证无效，请重新扫码")
    oid = db.scalar(select(RedemptionCredential.exchange_order_id).filter_by(token_hash=digest))
    if oid is None or (expected is not None and expected != oid):
        raise invalid
    order = lock_pending(db, oid)
    credential = db.scalar(select(RedemptionCredential).filter_by(
        exchange_order_id=oid, token_hash=digest, revoked_at=None, consumed_at=None).with_for_update())
    now = order_time()
    if credential is None or now < credential.issued_at:
        raise invalid
    if now >= credential.expires_at:
        raise APIError(409, "CREDENTIAL_EXPIRED", "凭证已过期，请会员刷新后重新扫码")
    actor = session.identity.account_id
    credential.consumed_at = order.verified_at = order.updated_at = now
    credential.consumed_by_account_id = order.verified_by_account_id = actor
    order.status = "verified"
    db.add(OperationLog(actor_account_id=actor, actor_role=session.identity.selected_role,
                        module="exchange_orders", action="verify", target_type="exchange_order",
                        target_id=oid, summary="success", created_at=now, request_id=request.state.request_id,
                        before_data={"status": "pending"}, after_data={"status": "verified"}))
    db.commit()
    return success(request, Verification(verified=True, verified_at=now))


@router.post("/exchange-orders/verify", response_model=SuccessEnvelope[Verification])
def scan(request: Request, body: Scan, db: Database, session: VerifySession) -> JSONResponse:
    return redeem(request, db, session, body, None)


@router.post("/exchange-orders/{id}/verify", response_model=SuccessEnvelope[Verification])
def verify(request: Request, id: UUID, body: Scan, db: Database, session: VerifySession) -> JSONResponse:
    return redeem(request, db, session, body, id)
