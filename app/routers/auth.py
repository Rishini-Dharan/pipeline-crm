from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user
from app.models import Membership, Role, Tenant, User
from app.schemas import AuthResponse, LoginRequest, MeResponse, MembershipOut, RefreshRequest, RegisterRequest
from app.security import decode_token, hash_password, issue_tokens, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    email = body.email.lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    # Tenant + user + owner membership in ONE transaction: no half-created accounts.
    tenant = Tenant(name=body.tenant_name)
    user = User(name=body.name, email=email, password_hash=hash_password(body.password))
    db.add_all([tenant, user])
    db.flush()
    db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.owner))
    db.commit()
    db.refresh(tenant)
    db.refresh(user)
    return {**issue_tokens(user.id), "user": user, "tenant": tenant}


@router.post("/login", response_model=AuthResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email.lower()).first()
    # Same error for unknown email and wrong password: no account enumeration.
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    membership = db.query(Membership).filter(Membership.user_id == user.id).first()
    if membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User belongs to no tenant")
    tenant = db.get(Tenant, membership.tenant_id)
    return {**issue_tokens(user.id), "user": user, "tenant": tenant}


@router.post("/refresh", response_model=AuthResponse)
def refresh(body: RefreshRequest, db: Session = Depends(get_db)):
    payload = decode_token(body.refresh_token, expected_type="refresh")
    if payload is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired refresh token")
    user = db.get(User, payload["sub"])
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User no longer exists")
    membership = db.query(Membership).filter(Membership.user_id == user.id).first()
    tenant = db.get(Tenant, membership.tenant_id) if membership else Tenant(id="", name="")
    return {**issue_tokens(user.id), "user": user, "tenant": tenant}


@router.get("/me", response_model=MeResponse)
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    memberships = db.query(Membership).filter(Membership.user_id == user.id).all()
    return {"user": user, "memberships": [MembershipOut.model_validate(m) for m in memberships]}
