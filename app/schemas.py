from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import Role, Stage


class OrmModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- auth --------------------------------------------------------------------

class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    tenant_name: str = Field(min_length=1, max_length=200)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserOut(OrmModel):
    id: str
    name: str
    email: str


class TenantOut(OrmModel):
    id: str
    name: str


class AuthResponse(TokenResponse):
    user: UserOut
    tenant: TenantOut


class MeResponse(BaseModel):
    user: UserOut
    memberships: list["MembershipOut"]


# --- members -----------------------------------------------------------------

class MembershipOut(OrmModel):
    id: str
    tenant_id: str
    user_id: str
    role: Role
    user: UserOut | None = None


class RoleUpdateRequest(BaseModel):
    role: Role


# --- pagination --------------------------------------------------------------

class Page(BaseModel):
    items: list
    total: int
    limit: int
    offset: int


# --- contacts ----------------------------------------------------------------

class ContactCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=50)
    company: str | None = Field(default=None, max_length=200)
    notes: str | None = None


class ContactUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=50)
    company: str | None = Field(default=None, max_length=200)
    notes: str | None = None


class ContactOut(OrmModel):
    id: str
    tenant_id: str
    name: str
    email: str | None
    phone: str | None
    company: str | None
    notes: str | None
    created_at: datetime
    updated_at: datetime


# --- deals -------------------------------------------------------------------

class DealCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    contact_id: str | None = None
    stage: Stage = Stage.lead
    value_cents: int = Field(default=0, ge=0)


class DealUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    contact_id: str | None = None
    stage: Stage | None = None
    value_cents: int | None = Field(default=None, ge=0)
    # Required on every update: the version the client last saw.
    version: int = Field(ge=1)


class DealOut(OrmModel):
    id: str
    tenant_id: str
    contact_id: str | None
    title: str
    stage: Stage
    value_cents: int
    version: int
    created_at: datetime
    updated_at: datetime
