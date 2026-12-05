from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Membership, Role, User
from app.security import decode_token


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    payload = decode_token(authorization.split(" ", 1)[1].strip(), expected_type="access")
    if payload is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired access token")
    user = db.get(User, payload["sub"])
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    return user


class TenantContext:
    def __init__(self, user: User, membership: Membership):
        self.user = user
        self.membership = membership
        self.tenant_id = membership.tenant_id

    @property
    def role(self) -> Role:
        return self.membership.role


def get_tenant_context(
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TenantContext:
    """Resolve + authorize the tenant for this request.

    Tenant-scoped routes must go through here — it is the single place that proves
    the caller is a member of the tenant whose rows they are about to touch.
    """
    memberships = db.query(Membership).filter(Membership.user_id == user.id).all()
    if not memberships:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User belongs to no tenant")
    if x_tenant_id is None:
        if len(memberships) > 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "X-Tenant-ID header required")
        membership = memberships[0]
    else:
        membership = next((m for m in memberships if m.tenant_id == x_tenant_id), None)
        if membership is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not a member of this tenant")
    return TenantContext(user=user, membership=membership)


def require_role(ctx: TenantContext, minimum: Role) -> None:
    if ctx.role.rank < minimum.rank:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires role >= {minimum.value}")
