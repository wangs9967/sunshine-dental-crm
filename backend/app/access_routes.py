from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import or_, select
from starlette.responses import JSONResponse

from app.assignments import (
    AssignmentCandidate, AssignmentView, TransferRequest, TransferResult, change_assignment, eligible_employees,
)
from app.auth.member import MemberView
from app.auth.routes import Authenticated, Database, MemberSession, Sessions, Settings, require_permission
from app.auth.scopes import current_customer_assignment, customer_scope, own_customer_scope, owned_order
from app.db.models import Account, CustomerAssignment, CustomerStatus, Member, StaffProfile
from app.directory import (
    AdminMemberView, CustomerView, Page, StaffView, admin_member_detail, count_rows, customer_detail, customer_view,
    customers, member_search, member_view,
)
from app.http import APIError, SuccessEnvelope, success
from app.staff_accounts import AdminStaffView, BindingInvitation, StaffCreate, StaffStatus, create_staff, issue_invitation, set_staff_status

router = APIRouter(prefix="/api/v1")
CustomerSession = Annotated[Authenticated, Depends(require_permission("R6"))]
AssignmentSession = Annotated[Authenticated, Depends(require_permission("R7"))]
AdminMemberSession = Annotated[Authenticated, Depends(require_permission("R11"))]
AdminStaffSession = Annotated[Authenticated, Depends(require_permission("R12"))]
StaffWriteSession = Annotated[Authenticated, Depends(require_permission("R13"))]
StaffSelfSession = Annotated[Authenticated, Depends(require_permission("R5"))]
PageNumber = Annotated[int, Query(ge=1, le=2147483647)]
PageSize = Annotated[int, Query(ge=1, le=100)]
SearchText = Annotated[str, Query(max_length=80)]
ProfileStatus = Literal["active", "disabled"]


class OrderView(BaseModel):
    model_config = ConfigDict(from_attributes=True, coerce_numbers_to_str=True)

    @field_validator("product_snapshot")
    @classmethod
    def public_snapshot(cls, value: dict[str, Any]) -> dict[str, Any]:
        return {key: value[key] for key in ("name", "category", "cover_image_key", "points_price") if key in value}

    @field_validator("created_at", "verified_at")
    @classmethod
    def utc(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value else None

    id: UUID
    order_no: str
    product_id: UUID
    product_snapshot: dict[str, Any]
    quantity: int
    points_cost_total: str
    status: str
    created_at: datetime
    verified_at: datetime | None


@router.get("/customers/{id}", tags=["customers"], response_model=SuccessEnvelope[CustomerView])
def read_customer(
    request: Request, id: UUID, db: Database, session: CustomerSession, settings: Settings,
) -> JSONResponse:
    return success(request, customer_detail(db, id, customer_scope(session.identity), settings))


@router.get("/staff/me/customers", tags=["customers"], response_model=SuccessEnvelope[Page[CustomerView]])
def list_staff_customers(
    request: Request, db: Database, session: CustomerSession, settings: Settings,
    page: PageNumber = 1, page_size: PageSize = 20, q: SearchText = "",
    visit_status: Literal["not_visited", "visited"] | None = None,
    consume_status: Literal["not_consumed", "consumed"] | None = None,
    deal_status: Literal["not_dealt", "dealt"] | None = None,
) -> JSONResponse:
    query = customers().where(own_customer_scope(session.identity))
    if keyword := q.strip():
        query = query.where(member_search(keyword, settings))
    for column, value in (
        (CustomerStatus.visit_status, visit_status), (CustomerStatus.consume_status, consume_status),
        (CustomerStatus.deal_status, deal_status),
    ):
        if value is not None:
            query = query.where(column == value)
    total = count_rows(db, query)
    rows = db.execute(query.order_by(Member.registered_at.desc(), Member.id.desc()).offset((page - 1) * page_size).limit(page_size))
    items = [customer_view(member, state, staff_id, settings) for member, state, staff_id in rows]
    return success(request, Page[CustomerView](items=items, page=page, page_size=page_size, total=total))


@router.get("/admin/members", tags=["admin"], response_model=SuccessEnvelope[Page[MemberView]])
def list_admin_members(
    request: Request, db: Database, session: AdminMemberSession, settings: Settings,
    page: PageNumber = 1, page_size: PageSize = 20, q: SearchText = "",
    status: ProfileStatus | None = None, staff_id: UUID | None = None,
) -> JSONResponse:
    query = select(Member)
    if keyword := q.strip():
        query = query.where(member_search(keyword, settings))
    if status is not None:
        query = query.where(Member.status == status)
    if staff_id is not None:
        query = query.where(current_customer_assignment(staff_id))
    total = count_rows(db, query)
    rows = db.scalars(query.order_by(Member.registered_at.desc(), Member.id.desc()).offset((page - 1) * page_size).limit(page_size))
    items = [member_view(member, settings) for member in rows]
    return success(request, Page[MemberView](items=items, page=page, page_size=page_size, total=total))


@router.get("/admin/members/{id}", tags=["admin"], response_model=SuccessEnvelope[AdminMemberView])
def read_admin_member(request: Request, id: UUID, db: Database, session: AdminMemberSession, settings: Settings) -> JSONResponse:
    return success(request, admin_member_detail(db, id, settings))


@router.get("/admin/staff", tags=["admin"], response_model=SuccessEnvelope[Page[AdminStaffView]])
def list_admin_staff(
    request: Request, db: Database, session: AdminStaffSession,
    page: PageNumber = 1, page_size: PageSize = 20, q: SearchText = "",
    role: Literal["employee", "manager", "admin"] | None = None, status: ProfileStatus | None = None,
) -> JSONResponse:
    query = select(StaffProfile, Account).join(Account, Account.id == StaffProfile.account_id)
    if keyword := q.strip():
        query = query.where(or_(
            StaffProfile.display_name.icontains(keyword, autoescape=True),
            StaffProfile.employee_no.icontains(keyword, autoescape=True),
        ))
    if role is not None:
        query = query.where(StaffProfile.role == role)
    if status is not None:
        query = query.where(StaffProfile.status == status)
    total = count_rows(db, query)
    rows = db.execute(query.order_by(StaffProfile.created_at.desc(), StaffProfile.id.desc()).offset((page - 1) * page_size).limit(page_size))
    items = [AdminStaffView.of(staff, account) for staff, account in rows]
    return success(request, Page[AdminStaffView](items=items, page=page, page_size=page_size, total=total))


@router.get("/admin/staff/{id}", tags=["admin"], response_model=SuccessEnvelope[AdminStaffView])
def read_admin_staff(request: Request, id: UUID, db: Database, session: AdminStaffSession) -> JSONResponse:
    staff = db.get(StaffProfile, id)
    if staff is None:
        raise APIError(404, "NOT_FOUND", "员工档案不存在")
    return success(request, AdminStaffView.of(staff, db.get_one(Account, staff.account_id)))


@router.post("/admin/staff", tags=["admin"], status_code=201, response_model=SuccessEnvelope[AdminStaffView])
def open_staff(request: Request, body: StaffCreate, db: Database, session: StaffWriteSession) -> JSONResponse:
    return success(request, create_staff(db, body, session.identity, request.state.request_id), status=201)


@router.post("/admin/staff/{id}/wechat-invitation", tags=["admin"], response_model=SuccessEnvelope[BindingInvitation])
def invite_staff(request: Request, id: UUID, db: Database, session: StaffWriteSession, sessions: Sessions) -> JSONResponse:
    return success(request, issue_invitation(db, sessions, id, session.identity, request.state.request_id))


@router.patch("/admin/staff/{id}", tags=["admin"], response_model=SuccessEnvelope[AdminStaffView])
def update_staff_status(request: Request, id: UUID, body: StaffStatus, db: Database,
                        session: StaffWriteSession, sessions: Sessions) -> JSONResponse:
    return success(request, set_staff_status(db, sessions, id, body.status, session.identity, request.state.request_id))


@router.get("/staff/me", tags=["staff"], response_model=SuccessEnvelope[StaffView])
def read_staff_self(request: Request, db: Database, session: StaffSelfSession) -> JSONResponse:
    staff = db.scalar(select(StaffProfile).where(StaffProfile.account_id == session.identity.account_id))
    if staff is None:
        raise APIError(404, "NOT_FOUND", "员工档案不存在")
    return success(request, StaffView.model_validate(staff))


@router.get("/admin/assignments", tags=["assignments"], response_model=SuccessEnvelope[Page[AssignmentView]])
def list_assignments(
    request: Request, db: Database, session: AssignmentSession,
    page: PageNumber = 1, page_size: PageSize = 20,
    member_id: UUID | None = None, staff_id: UUID | None = None, is_current: bool | None = None,
) -> JSONResponse:
    query = (
        select(CustomerAssignment, StaffProfile.display_name)
        .join(StaffProfile, StaffProfile.id == CustomerAssignment.staff_id)
    )
    if member_id is not None:
        query = query.where(CustomerAssignment.member_id == member_id)
    if staff_id is not None:
        query = query.where(CustomerAssignment.staff_id == staff_id)
    if is_current is not None:
        query = query.where(CustomerAssignment.is_current.is_(is_current))
    total = count_rows(db, query)
    query = query.order_by(CustomerAssignment.started_at.desc(), CustomerAssignment.id.desc())
    rows = db.execute(query.offset((page - 1) * page_size).limit(page_size))
    items = [AssignmentView.from_record(assignment, staff_name) for assignment, staff_name in rows]
    return success(request, Page[AssignmentView](items=items, page=page, page_size=page_size, total=total))


@router.get("/admin/assignments/candidates", tags=["assignments"], response_model=SuccessEnvelope[Page[AssignmentCandidate]])
def list_assignment_candidates(
    request: Request, db: Database, session: AssignmentSession,
    page: PageNumber = 1, page_size: PageSize = 20, q: SearchText = "",
) -> JSONResponse:
    query = eligible_employees()
    if keyword := q.strip():
        query = query.where(StaffProfile.display_name.icontains(keyword, autoescape=True))
    total = count_rows(db, query)
    query = query.order_by(StaffProfile.display_name, StaffProfile.id)
    rows = db.scalars(query.offset((page - 1) * page_size).limit(page_size))
    items = [AssignmentCandidate(id=staff.id, display_name=staff.display_name) for staff in rows]
    return success(request, Page[AssignmentCandidate](items=items, page=page, page_size=page_size, total=total))


@router.post("/customers/{id}/transfer", tags=["assignments"], response_model=SuccessEnvelope[TransferResult])
def transfer_customer(
    request: Request, id: UUID, body: TransferRequest, db: Database, session: AssignmentSession,
) -> JSONResponse:
    return success(request, change_assignment(db, id, body, session.identity, request.state.request_id))


@router.get("/exchange-orders/{id}", tags=["exchange-orders"], response_model=SuccessEnvelope[OrderView])
def order_detail(request: Request, id: UUID, db: Database, session: MemberSession) -> JSONResponse:
    order = owned_order(db, session.identity.account_id, id)
    return success(request, OrderView.model_validate(order))
