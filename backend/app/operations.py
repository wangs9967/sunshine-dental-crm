import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, get_args
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator
from sqlalchemy import func, select, update

from app.access_routes import AdminMemberSession, CustomerSession, PageNumber, PageSize, StaffSelfSession
from app.auth.audit import AuthOutcome
from app.auth.permissions import ALLOWED
from app.auth.routes import Authenticated, Database, Settings, require_permission
from app.auth.scopes import customer_scope
from app.auth.wechat import invitation_image
from app.db.models import (
    CustomerStatus, EmployeeQrToken, ExchangeOrder, FollowupTask, Member, OperationLog, Product, StaffProfile,
)
from app.directory import CustomerView, Page, count_rows, customer_detail
from app.followups import From, lock_member, validate_range
from app.http import APIError, SuccessEnvelope, success

router = APIRouter(prefix="/api/v1")
AuditSession = Annotated[Authenticated, Depends(require_permission("R18"))]
ConfigSession = Annotated[Authenticated, Depends(require_permission("R17"))]


@router.get("/clinic-profile")
def clinic(request: Request, settings: Settings):
    return success(request, {
        "name": "阳光口腔", "phone": settings.clinic_phone, "address": settings.clinic_address,
        "latitude": settings.clinic_latitude, "longitude": settings.clinic_longitude,
        "privacy": settings.clinic_privacy_text, "terms": settings.clinic_terms_text,
    })


class StatusPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    visit_status: Literal["visited", "not_visited"] | None = None
    consume_status: Literal["consumed", "not_consumed"] | None = None
    deal_status: Literal["dealt", "not_dealt"] | None = None

    @model_validator(mode="after")
    def require_change(self) -> "StatusPatch":
        if not self.model_fields_set or None in self.model_dump(exclude_unset=True).values():
            raise ValueError("请提供有效的客户状态")
        return self


@router.post("/customers/{id}/status", include_in_schema=False)
@router.patch("/customers/{id}/status", response_model=SuccessEnvelope[CustomerView])
def update_status(request: Request, id: UUID, body: StatusPatch, db: Database,
                  session: CustomerSession, settings: Settings):
    # Native wx.request has no PATCH verb. Only this endpoint accepts an explicit override.
    if request.method == "POST" and request.headers.get("x-http-method-override") != "PATCH":
        raise APIError(405, "METHOD_NOT_ALLOWED", "请使用 PATCH")
    lock_member(db, id)
    scope = customer_scope(session.identity)
    state = db.scalar(select(CustomerStatus).join(Member, Member.id == CustomerStatus.member_id)
                      .where(Member.id == id, scope).with_for_update(of=CustomerStatus))
    if state is None:
        raise APIError(404, "NOT_FOUND", "客户不存在或已转移")
    changes = body.model_dump(exclude_unset=True)
    before = {field: getattr(state, field) for field in changes}
    for field, value in changes.items():
        setattr(state, field, value)
    state.updated_at = datetime.now(UTC)
    state.updated_by_account_id = session.identity.account_id
    db.add(OperationLog(
        module="customers", action="update_status", target_type="member", target_id=id,
        actor_account_id=session.identity.account_id, actor_role=session.identity.selected_role,
        summary="success", request_id=request.state.request_id, before_data=before, after_data=changes,
    ))
    db.flush()
    result = customer_detail(db, id, scope, settings)
    db.commit()
    return success(request, result)


@router.get("/admin/dashboard")
def dashboard(request: Request, db: Database, session: AdminMemberSession):
    row = db.execute(select(
        select(func.count(Member.id)).scalar_subquery().label("members"),
        select(func.count(FollowupTask.id)).where(FollowupTask.status.in_(("pending", "postponed")))
        .scalar_subquery().label("pending_tasks"),
        select(func.count(Product.id)).where(Product.status == "published")
        .scalar_subquery().label("published_products"),
        select(func.count(ExchangeOrder.id)).where(ExchangeOrder.status == "pending")
        .scalar_subquery().label("pending_orders"),
        func.statement_timestamp().label("as_of"),
    )).mappings().one()
    return success(request, dict(row))


@router.get("/admin/settings")
def configuration(request: Request, session: ConfigSession, settings: Settings):
    return success(request, {"BUSINESS_TIMEZONE": settings.business_timezone})


@router.get("/admin/roles")
def roles(request: Request, session: AuditSession):
    return success(request, [
        {"role": role, "permissions": [key for key, allowed in ALLOWED.items() if role in allowed]}
        for role in ("member", "employee", "manager", "admin")
    ])


AUDIT_OUTCOMES = {*get_args(AuthOutcome), "FORBIDDEN", "FEATURE_NOT_AVAILABLE", "POINTS_INSUFFICIENT"}


class AuditRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime
    actor_account_id: UUID | None
    actor_role: str
    module: str
    action: str
    target_type: str | None
    target_id: UUID | None
    request_id: UUID | None
    outcome: str | None = None

    @classmethod
    def public(cls, row: OperationLog) -> "AuditRow":
        # Legacy summaries can contain free text. Only expose known outcomes and server UUIDs.
        try:
            request_id = UUID(row.request_id) if row.request_id else None
        except ValueError:
            request_id = None
        return cls(id=row.id, created_at=row.created_at, actor_account_id=row.actor_account_id,
                   actor_role=row.actor_role, module=row.module, action=row.action,
                   target_type=row.target_type, target_id=row.target_id,
                   request_id=request_id if request_id and request_id.version == 4 else None,
                   outcome=row.summary if row.summary in AUDIT_OUTCOMES else None)


@router.get("/admin/audit-logs", response_model=SuccessEnvelope[Page[AuditRow]])
def audit_logs(request: Request, db: Database, session: AuditSession,
               page: PageNumber = 1, page_size: PageSize = 20,
               module: Annotated[str | None, Query(max_length=40)] = None,
               action: Annotated[str | None, Query(max_length=80)] = None,
               actor_account_id: UUID | None = None, start: From = None, to: AwareDatetime | None = None):
    validate_range(start, to)
    query = select(OperationLog)
    for field, value in ((OperationLog.module, module), (OperationLog.action, action),
                         (OperationLog.actor_account_id, actor_account_id)):
        if value is not None:
            query = query.where(field == value)
    if start is not None:
        query = query.where(OperationLog.created_at >= start)
    if to is not None:
        query = query.where(OperationLog.created_at < to)
    total = count_rows(db, query)
    rows = db.scalars(query.order_by(OperationLog.created_at.desc(), OperationLog.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    return success(request, Page[AuditRow](items=[AuditRow.public(row) for row in rows],
                                           page=page, page_size=page_size, total=total))


def active_staff(db: Database, session: StaffSelfSession, *, lock: bool = False) -> UUID:
    query = select(StaffProfile.id).where(
        StaffProfile.account_id == session.identity.account_id, StaffProfile.status == "active",
        StaffProfile.disabled_at.is_(None), StaffProfile.role == session.identity.selected_role,
    )
    staff_id = db.scalar(query.with_for_update() if lock else query)
    if staff_id is None:
        raise APIError(403, "FORBIDDEN", "员工身份不可用")
    return staff_id


@router.get("/staff/me/qr-code")
def source_status(request: Request, session: StaffSelfSession, db: Database, settings: Settings):
    staff_id = active_staff(db, session)
    row = db.scalar(select(EmployeeQrToken).where(EmployeeQrToken.staff_id == staff_id)
                    .order_by(EmployeeQrToken.created_at.desc(), EmployeeQrToken.id.desc()).limit(1))
    status = "none"
    if row:
        status = "revoked" if row.revoked_at else ("expired" if row.expires_at <= datetime.now(UTC) else "active")
    return success(request, {
        "status": status, "expires_at": row.expires_at if row else None,
        "can_rotate": bool(settings.wechat_app_id and settings.wechat_app_secret),
    })


@router.post("/staff/me/qr-token/rotate")
def rotate_source(request: Request, session: StaffSelfSession, db: Database, settings: Settings):
    scene = secrets.token_urlsafe(24)
    image = invitation_image(scene, settings)
    staff_id = active_staff(db, session, lock=True)
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=settings.employee_qr_ttl_seconds)
    db.execute(update(EmployeeQrToken).where(
        EmployeeQrToken.staff_id == staff_id, EmployeeQrToken.revoked_at.is_(None),
        EmployeeQrToken.expires_at > now,
    ).values(revoked_at=now))
    db.add(EmployeeQrToken(staff_id=staff_id, token_hash=hashlib.sha256(scene.encode("ascii")).digest(),
                           expires_at=expiry, created_at=now))
    db.add(OperationLog(module="staff", action="rotate_source", target_type="staff", target_id=staff_id,
                        actor_account_id=session.identity.account_id, actor_role=session.identity.selected_role,
                        summary="success", request_id=request.state.request_id))
    db.commit()
    mime = "png" if image.startswith(bytes.fromhex("89504e47")) else "jpeg"
    return success(request, {"image": f"data:image/{mime};base64," + base64.b64encode(image).decode("ascii"),
                             "expires_at": expiry})
