from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from typing import Literal

from app.models import Band, BookingStatus, Channel, DeliveryStatus, JobStatus, Role, Stage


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


# --- follow-up jobs (M2) -----------------------------------------------------

class FollowUpCreate(BaseModel):
    channel: Channel = Channel.dry_run
    template_key: str = Field(min_length=1, max_length=100)
    recipient: str = Field(min_length=1, max_length=500)
    payload: dict | None = None
    contact_id: str | None = None
    deal_id: str | None = None
    scheduled_at: datetime | None = None
    # IANA name ("Asia/Kolkata"), "UTC", or fixed offset ("+05:30", "-05:00").
    recipient_timezone: str = Field(default="UTC", max_length=64)
    max_attempts: int = Field(default=3, ge=1, le=10)


class FollowUpOut(OrmModel):
    id: str
    tenant_id: str
    contact_id: str | None
    deal_id: str | None
    channel: Channel
    template_key: str
    recipient: str
    payload: dict | None
    status: JobStatus
    idempotency_key: str | None
    recipient_timezone: str
    scheduled_at: datetime
    next_attempt_at: datetime
    attempts: int
    max_attempts: int
    defer_count: int
    last_error: str | None
    intent_at: datetime | None
    sent_at: datetime | None
    dead_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ResolveRequest(BaseModel):
    outcome: Literal["sent", "unsent"]


class RunDueRequest(BaseModel):
    # Ops/testing override: evaluate due-ness and business hours as of this instant
    # instead of wall-clock now. Admin-only endpoint.
    now: datetime | None = None


class RunDueResponse(BaseModel):
    processed: int
    sent: int
    retried: int
    dead_letter: int
    needs_review: int
    deferred: int
    recovered: int


# --- bookings (M3) -----------------------------------------------------------

class BookingCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    host_user_id: str
    start_at: datetime
    end_at: datetime
    timezone: str = Field(default="UTC", max_length=64)
    contact_id: str | None = None
    deal_id: str | None = None
    notes: str | None = None
    remind_before_minutes: int = Field(default=30, ge=0, le=10080)


class BookingUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    notes: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    timezone: str | None = Field(default=None, max_length=64)
    remind_before_minutes: int | None = Field(default=None, ge=0, le=10080)
    # Required on every update: the version the client last saw (409 if stale).
    version: int = Field(ge=1)


class BookingOut(OrmModel):
    id: str
    tenant_id: str
    contact_id: str | None
    deal_id: str | None
    reminder_job_id: str | None
    host_user_id: str
    title: str
    notes: str | None
    start_at: datetime
    end_at: datetime
    timezone: str
    status: BookingStatus
    remind_before_minutes: int
    version: int
    created_at: datetime
    updated_at: datetime


class SlotOut(BaseModel):
    start_at: datetime
    end_at: datetime


class AvailabilityOut(BaseModel):
    host_user_id: str
    date: str
    timezone: str
    slot_minutes: int
    duration_minutes: int
    slots: list[SlotOut]


# --- webhooks (M4) -----------------------------------------------------------

class WebhookEndpointCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    events: list[str] = Field(min_length=1)
    description: str | None = Field(default=None, max_length=300)


class WebhookEndpointUpdate(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    events: list[str] | None = Field(default=None, min_length=1)
    description: str | None = Field(default=None, max_length=300)
    is_active: bool | None = None


class WebhookEndpointOut(OrmModel):
    id: str
    tenant_id: str
    url: str
    description: str | None
    events: list
    is_active: bool
    secret_hint: str
    created_at: datetime
    updated_at: datetime


class WebhookEndpointCreateResponse(WebhookEndpointOut):
    # Shown exactly once, at creation. Never returned by any other route.
    secret: str


class WebhookDeliveryOut(OrmModel):
    id: str
    tenant_id: str
    endpoint_id: str
    event_type: str
    payload: dict
    status: DeliveryStatus
    attempts: int
    max_attempts: int
    next_attempt_at: datetime
    response_code: int | None
    last_error: str | None
    intent_at: datetime | None
    delivered_at: datetime | None
    dead_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DeliveryRunResponse(BaseModel):
    processed: int
    delivered: int
    retried: int
    dead_letter: int
    needs_review: int
    recovered: int


# --- AI plug-ins (M5): lead scoring + inbox triage --------------------------

class LeadScoreCreate(BaseModel):
    contact_id: str


class LeadScoreOut(OrmModel):
    id: str
    tenant_id: str
    contact_id: str
    created_by: str
    scorer: str
    score: int
    band: Band
    reasons: list
    signals: dict
    needs_review: bool
    reviewed_by: str | None
    reviewed_at: datetime | None
    created_at: datetime


class InboxMessageCreate(BaseModel):
    body: str = Field(min_length=1)
    subject: str | None = Field(default=None, max_length=500)
    from_address: str | None = Field(default=None, max_length=320)
    contact_id: str | None = None


class InboxReviewRequest(BaseModel):
    category_override: str | None = None


class InboxMessageOut(OrmModel):
    id: str
    tenant_id: str
    contact_id: str | None
    created_by: str
    from_address: str | None
    subject: str | None
    body: str
    category: str
    final_category: str | None
    confidence: float
    reasons: list
    needs_review: bool
    status: str
    reviewed_by: str | None
    reviewed_at: datetime | None
    created_at: datetime
    updated_at: datetime
