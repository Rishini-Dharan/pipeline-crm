from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import TenantContext, get_tenant_context, require_role
from app.models import Membership, Role
from app.schemas import MembershipOut, RoleUpdateRequest

router = APIRouter(prefix="/members", tags=["members"])


def _owner_count(db: Session, tenant_id: str) -> int:
    return (
        db.query(Membership)
        .filter(Membership.tenant_id == tenant_id, Membership.role == Role.owner)
        .count()
    )


@router.get("", response_model=list[MembershipOut])
def list_members(db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    rows = (
        db.query(Membership)
        .filter(Membership.tenant_id == ctx.tenant_id)
        .order_by(Membership.created_at, Membership.id)
        .all()
    )
    return [MembershipOut.model_validate(m) for m in rows]


@router.patch("/{membership_id}", response_model=MembershipOut)
def update_role(
    membership_id: str, body: RoleUpdateRequest,
    db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context),
):
    require_role(ctx, Role.admin)
    membership = (
        db.query(Membership)
        .filter(Membership.id == membership_id, Membership.tenant_id == ctx.tenant_id)
        .first()
    )
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Membership not found")
    if membership.role is Role.owner and body.role is not Role.owner and _owner_count(db, ctx.tenant_id) <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "Cannot demote the last owner of a tenant")
    # Only an owner may grant/promote to owner.
    if body.role is Role.owner and ctx.role is not Role.owner:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an owner can grant the owner role")
    membership.role = body.role
    db.commit()
    db.refresh(membership)
    return membership
