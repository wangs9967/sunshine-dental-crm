from uuid import UUID

from sqlalchemy import ColumnElement, false, select, true
from sqlalchemy.orm import Session

from app.auth.identity import Identity, Role
from app.db.models import CustomerAssignment, ExchangeOrder, FollowupTask, Member, StaffProfile
from app.http import APIError


def _staff_id(identity: Identity, role: Role | None) -> ColumnElement[UUID]:
    return select(StaffProfile.id).where(
        StaffProfile.account_id == identity.account_id, StaffProfile.role == role,
        StaffProfile.status == "active", StaffProfile.disabled_at.is_(None),
    ).scalar_subquery()


def customer_scope(identity: Identity) -> ColumnElement[bool]:
    """Customer visibility for an identity authorized by the R6 route."""
    if identity.selected_role in ("manager", "admin"):
        return true()
    if identity.selected_role != "employee":
        return false()
    return current_customer_assignment(_staff_id(identity, "employee"))


def current_customer_assignment(staff_id: UUID | ColumnElement[UUID]) -> ColumnElement[bool]:
    return select(CustomerAssignment.id).where(
        CustomerAssignment.member_id == Member.id, CustomerAssignment.is_current.is_(True),
        CustomerAssignment.staff_id == staff_id,
    ).correlate(Member).exists()


def own_customer_scope(identity: Identity) -> ColumnElement[bool]:
    """Restrict an R6 caller to its own current customer assignments."""
    return current_customer_assignment(_staff_id(identity, identity.selected_role))


def task_scope(identity: Identity) -> ColumnElement[bool]:
    """Task visibility for an identity authorized by the R8 route."""
    if identity.selected_role in ("manager", "admin"):
        return true()
    if identity.selected_role != "employee":
        return false()
    return (
        (FollowupTask.assigned_staff_id == _staff_id(identity, "employee"))
        & select(CustomerAssignment.id).where(
            CustomerAssignment.member_id == FollowupTask.member_id,
            CustomerAssignment.is_current.is_(True),
            CustomerAssignment.staff_id == FollowupTask.assigned_staff_id,
        ).correlate(FollowupTask).exists()
    )


def owned_order(db: Session, account_id: UUID, order_id: UUID) -> ExchangeOrder:
    """Look up an order for the member account authorized by the R2 route."""
    order = db.scalar(
        select(ExchangeOrder).join(Member).where(
            ExchangeOrder.id == order_id, Member.account_id == account_id, Member.status == "active",
        ),
    )
    if order is None:
        raise APIError(404, "NOT_FOUND", "订单不存在")
    return order
