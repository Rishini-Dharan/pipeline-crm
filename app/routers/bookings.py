from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.availability import free_slots
from app.db import get_db
from app.deps import TenantContext, get_tenant_context, require_role
from app.jobs.engine import aware, parse_timezone
from app.models import (
    Booking,
    BookingStatus,
    Channel,
    Contact,
    Deal,
    FollowUpJob,
    JobStatus,
    Membership,
    Role,
    User,
)
from app.pagination import paginate_query
from app.schemas import AvailabilityOut, BookingCreate, BookingOut, BookingUpdate, Page, SlotOut
from app.webhooks import emit_event

router = APIRouter(prefix="/bookings", tags=["bookings"])

OVERLAP_MSG = "host already has a booking overlapping that time"


def _utc(dt: datetime) -> datetime:
    """Normalize to UTC on write (SQLite drops tzinfo keeping wall time)."""
    return aware(dt).astimezone(timezone.utc)


def _validate_tz(name: str):
    try:
        return parse_timezone(name)
    except ValueError as e:
        raise HTTPException(422, str(e))


def _get_booking(db: Session, ctx: TenantContext, booking_id: str) -> Booking:
    booking = (
        db.query(Booking)
        .filter(Booking.id == booking_id, Booking.tenant_id == ctx.tenant_id)
        .first()
    )
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found")
    return booking


def _check_host_member(db: Session, ctx: TenantContext, host_user_id: str) -> None:
    found = (
        db.query(Membership)
        .filter(Membership.tenant_id == ctx.tenant_id, Membership.user_id == host_user_id)
        .first()
    )
    if found is None:
        raise HTTPException(422, "host_user_id is not a member of this tenant")


def _check_contact_deal(db: Session, ctx: TenantContext, contact_id, deal_id) -> None:
    if contact_id is not None:
        found = db.query(Contact).filter(
            Contact.id == contact_id, Contact.tenant_id == ctx.tenant_id
        ).first()
        if found is None:
            raise HTTPException(422, "contact_id does not exist in this tenant")
    if deal_id is not None:
        found = db.query(Deal).filter(
            Deal.id == deal_id, Deal.tenant_id == ctx.tenant_id
        ).first()
        if found is None:
            raise HTTPException(422, "deal_id does not exist in this tenant")


def _has_overlap(db: Session, host_user_id: str, start: datetime, end: datetime, exclude_id: str | None = None) -> bool:
    """Fast-path pre-check only. The database guard (install_booking_guards) is the
    real enforcement — this just avoids a doomed insert in the common case."""
    rows = (
        db.query(Booking)
        .filter(Booking.host_user_id == host_user_id, Booking.status == BookingStatus.booked)
        .all()
    )
    for b in rows:
        if exclude_id and b.id == exclude_id:
            continue
        if _utc(b.start_at) < end and _utc(b.end_at) > start:
            return True
    return False


def _reminder_recipient(db: Session, booking: Booking) -> str:
    if booking.contact_id:
        contact = db.get(Contact, booking.contact_id)
        if contact is not None and contact.email:
            return contact.email
    host = db.get(User, booking.host_user_id)
    return host.email if host is not None else booking.host_user_id


def _new_reminder(db: Session, ctx: TenantContext, booking: Booking) -> FollowUpJob | None:
    if booking.remind_before_minutes <= 0 or booking.status != BookingStatus.booked:
        return None
    scheduled = _utc(aware(booking.start_at) - timedelta(minutes=booking.remind_before_minutes))
    job = FollowUpJob(
        tenant_id=booking.tenant_id,
        contact_id=booking.contact_id,
        deal_id=booking.deal_id,
        created_by=ctx.user.id,
        channel=Channel.dry_run,
        template_key="booking_reminder",
        recipient=_reminder_recipient(db, booking),
        payload={"booking_id": booking.id, "title": booking.title, "start_at": _utc(booking.start_at).isoformat()},
        idempotency_key=f"booking-{booking.id}-reminder",
        recipient_timezone=booking.timezone,
        scheduled_at=scheduled,
        next_attempt_at=scheduled,
    )
    db.add(job)
    return job


def _delete_pending_reminder(db: Session, booking: Booking) -> None:
    if not booking.reminder_job_id:
        return
    job = db.get(FollowUpJob, booking.reminder_job_id)
    if job is not None and job.status == JobStatus.pending:
        db.delete(job)
    booking.reminder_job_id = None


def _sync_reminder(db: Session, ctx: TenantContext, booking: Booking) -> None:
    """Keep the M2 reminder job aligned after a reschedule (same transaction)."""
    if booking.remind_before_minutes <= 0:
        _delete_pending_reminder(db, booking)
        return
    if booking.reminder_job_id:
        job = db.get(FollowUpJob, booking.reminder_job_id)
        if job is not None and job.status == JobStatus.pending:
            scheduled = _utc(aware(booking.start_at) - timedelta(minutes=booking.remind_before_minutes))
            job.scheduled_at = scheduled
            job.next_attempt_at = scheduled
            return
        if job is not None:
            return  # already sent/review: never duplicate a reminder
    job = _new_reminder(db, ctx, booking)
    if job is not None:
        db.flush()
        booking.reminder_job_id = job.id


@router.post("", response_model=BookingOut, status_code=status.HTTP_201_CREATED)
def create_booking(body: BookingCreate, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    _validate_tz(body.timezone)
    start_at, end_at = _utc(body.start_at), _utc(body.end_at)
    if end_at <= start_at:
        raise HTTPException(422, "end_at must be after start_at")
    _check_host_member(db, ctx, body.host_user_id)
    _check_contact_deal(db, ctx, body.contact_id, body.deal_id)
    if _has_overlap(db, body.host_user_id, start_at, end_at):
        raise HTTPException(status.HTTP_409_CONFLICT, OVERLAP_MSG)

    booking = Booking(
        tenant_id=ctx.tenant_id,
        contact_id=body.contact_id,
        deal_id=body.deal_id,
        host_user_id=body.host_user_id,
        created_by=ctx.user.id,
        title=body.title,
        notes=body.notes,
        start_at=start_at,
        end_at=end_at,
        timezone=body.timezone,
        remind_before_minutes=body.remind_before_minutes,
    )
    db.add(booking)
    try:
        db.flush()
        job = _new_reminder(db, ctx, booking)
        if job is not None:
            db.flush()
            booking.reminder_job_id = job.id
        emit_event(db, ctx.tenant_id, "booking.created", BookingOut.model_validate(booking).model_dump(mode="json"))
        db.commit()
    except IntegrityError:
        # Lost the race: the DB guard (exclusion constraint / trigger) caught an
        # overlapping booking the pre-check didn't see. That is its job.
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, OVERLAP_MSG)
    db.refresh(booking)
    return booking


@router.get("/availability", response_model=AvailabilityOut)
def availability(
    host_user_id: str,
    day: date = Query(alias="date"),
    tz_name: str = Query(default="UTC", alias="timezone"),
    slot_minutes: int = Query(default=30, ge=5, le=240),
    duration_minutes: int = Query(default=30, ge=5, le=480),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    tz = _validate_tz(tz_name)
    _check_host_member(db, ctx, host_user_id)
    slots = free_slots(db, host_user_id, day, tz, slot_minutes=slot_minutes, duration_minutes=duration_minutes)
    return {
        "host_user_id": host_user_id,
        "date": day.isoformat(),
        "timezone": tz_name,
        "slot_minutes": slot_minutes,
        "duration_minutes": duration_minutes,
        "slots": [SlotOut(start_at=s, end_at=e) for s, e in slots],
    }


@router.get("", response_model=Page)
def list_bookings(
    booking_status: BookingStatus | None = Query(default=None, alias="status"),
    host_user_id: str | None = Query(default=None),
    contact_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(Booking).filter(Booking.tenant_id == ctx.tenant_id)
    if booking_status is not None:
        q = q.filter(Booking.status == booking_status)
    if host_user_id:
        q = q.filter(Booking.host_user_id == host_user_id)
    if contact_id:
        q = q.filter(Booking.contact_id == contact_id)
    total = q.with_entities(func.count(Booking.id)).scalar()
    rows = q.order_by(Booking.start_at, Booking.id).offset(offset).limit(limit).all()
    return paginate_query([BookingOut.model_validate(b) for b in rows], total=total, limit=limit, offset=offset)


@router.get("/{booking_id}", response_model=BookingOut)
def get_booking(booking_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_booking(db, ctx, booking_id)


@router.patch("/{booking_id}", response_model=BookingOut)
def update_booking(
    booking_id: str,
    body: BookingUpdate,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    booking = _get_booking(db, ctx, booking_id)
    if booking.status == BookingStatus.cancelled:
        raise HTTPException(status.HTTP_409_CONFLICT, "cannot modify a cancelled booking")
    if body.version != booking.version:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Stale version: client sent {body.version}, current is {booking.version}",
        )
    data = body.model_dump(exclude_unset=True)
    data.pop("version", None)
    if "timezone" in data:
        _validate_tz(data["timezone"])

    new_start = _utc(data["start_at"]) if "start_at" in data else _utc(booking.start_at)
    new_end = _utc(data["end_at"]) if "end_at" in data else _utc(booking.end_at)
    if new_end <= new_start:
        raise HTTPException(422, "end_at must be after start_at")
    if _has_overlap(db, booking.host_user_id, new_start, new_end, exclude_id=booking.id):
        raise HTTPException(status.HTTP_409_CONFLICT, OVERLAP_MSG)

    for field, value in data.items():
        if field in ("start_at", "end_at"):
            value = _utc(value)
        setattr(booking, field, value)
    booking.version += 1
    _sync_reminder(db, ctx, booking)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, OVERLAP_MSG)
    db.refresh(booking)
    return booking


@router.post("/{booking_id}/cancel", response_model=BookingOut)
def cancel_booking(booking_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    booking = _get_booking(db, ctx, booking_id)
    is_admin = ctx.role.rank >= Role.admin.rank
    if not (is_admin or booking.created_by == ctx.user.id or booking.host_user_id == ctx.user.id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the creator, host, or an admin can cancel")
    if booking.status == BookingStatus.cancelled:
        raise HTTPException(status.HTTP_409_CONFLICT, "booking is already cancelled")
    booking.status = BookingStatus.cancelled
    booking.version += 1
    _delete_pending_reminder(db, booking)
    emit_event(db, ctx.tenant_id, "booking.cancelled", BookingOut.model_validate(booking).model_dump(mode="json"))
    db.commit()
    db.refresh(booking)
    return booking
