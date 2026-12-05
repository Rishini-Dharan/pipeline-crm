from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, status
from datetime import timezone

from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import TenantContext, get_tenant_context, require_role
from app.jobs.adapters import get_delivery_adapters
from app.jobs.engine import aware, parse_timezone, process_due_jobs, resolve_job, utcnow
from app.models import Contact, Deal, FollowUpJob, JobStatus, Role
from app.pagination import paginate_query
from app.schemas import FollowUpCreate, FollowUpOut, Page, ResolveRequest, RunDueRequest, RunDueResponse

router = APIRouter(prefix="/follow-ups", tags=["follow-ups"])


def _get_job(db: Session, ctx: TenantContext, job_id: str) -> FollowUpJob:
    job = (
        db.query(FollowUpJob)
        .filter(FollowUpJob.id == job_id, FollowUpJob.tenant_id == ctx.tenant_id)
        .first()
    )
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Follow-up job not found")
    return job


def _existing_by_key(db: Session, ctx: TenantContext, key: str | None) -> FollowUpJob | None:
    if not key:
        return None
    return (
        db.query(FollowUpJob)
        .filter(FollowUpJob.tenant_id == ctx.tenant_id, FollowUpJob.idempotency_key == key)
        .first()
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_follow_up(
    body: FollowUpCreate,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    # Replay first: a retried create with the same key returns the original job.
    existing = _existing_by_key(db, ctx, idempotency_key)
    if existing is not None:
        return JSONResponse(status_code=200, content=FollowUpOut.model_validate(existing).model_dump(mode="json"))

    try:
        parse_timezone(body.recipient_timezone)
    except ValueError as e:
        raise HTTPException(422, str(e))

    if body.contact_id is not None:
        found = db.query(Contact).filter(
            Contact.id == body.contact_id, Contact.tenant_id == ctx.tenant_id
        ).first()
        if found is None:
            raise HTTPException(422, "contact_id does not exist in this tenant")
    if body.deal_id is not None:
        found = db.query(Deal).filter(
            Deal.id == body.deal_id, Deal.tenant_id == ctx.tenant_id
        ).first()
        if found is None:
            raise HTTPException(422, "deal_id does not exist in this tenant")

    scheduled_at = (aware(body.scheduled_at) or utcnow()).astimezone(timezone.utc)
    job = FollowUpJob(
        tenant_id=ctx.tenant_id,
        contact_id=body.contact_id,
        deal_id=body.deal_id,
        created_by=ctx.user.id,
        channel=body.channel,
        template_key=body.template_key,
        recipient=body.recipient,
        payload=body.payload,
        idempotency_key=idempotency_key,
        recipient_timezone=body.recipient_timezone,
        scheduled_at=scheduled_at,
        next_attempt_at=scheduled_at,
        max_attempts=body.max_attempts,
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        # Lost a race with a concurrent create using the same key: return the winner.
        db.rollback()
        existing = _existing_by_key(db, ctx, idempotency_key)
        if existing is not None:
            return JSONResponse(status_code=200, content=FollowUpOut.model_validate(existing).model_dump(mode="json"))
        raise
    db.refresh(job)
    return JSONResponse(status_code=201, content=FollowUpOut.model_validate(job).model_dump(mode="json"))


@router.post("/run-due", response_model=RunDueResponse)
def run_due(
    body: RunDueRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
    adapters: dict = Depends(get_delivery_adapters),
):
    """Process due jobs synchronously now (the background worker does this on a
    poll loop when JOBS_ENABLED=true; this endpoint is for demos/tests/ops).
    Optional `now` (admin-only) evaluates due-ness/business hours at that instant."""
    require_role(ctx, Role.admin)
    settings = get_settings()
    return process_due_jobs(
        db, adapters,
        now=aware(body.now) if body and body.now else None,
        batch_size=settings.jobs_batch_size,
        retry_base_seconds=settings.retry_base_seconds,
        visibility_seconds=settings.jobs_visibility_seconds,
    )


@router.get("", response_model=Page)
def list_follow_ups(
    job_status: JobStatus | None = Query(default=None, alias="status"),
    contact_id: str | None = Query(default=None),
    deal_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(FollowUpJob).filter(FollowUpJob.tenant_id == ctx.tenant_id)
    if job_status is not None:
        q = q.filter(FollowUpJob.status == job_status)
    if contact_id:
        q = q.filter(FollowUpJob.contact_id == contact_id)
    if deal_id:
        q = q.filter(FollowUpJob.deal_id == deal_id)
    total = q.with_entities(func.count(FollowUpJob.id)).scalar()
    rows = q.order_by(FollowUpJob.next_attempt_at, FollowUpJob.id).offset(offset).limit(limit).all()
    return paginate_query([FollowUpOut.model_validate(j) for j in rows], total=total, limit=limit, offset=offset)


@router.get("/{job_id}", response_model=FollowUpOut)
def get_follow_up(job_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_job(db, ctx, job_id)


@router.post("/{job_id}/resolve", response_model=FollowUpOut)
def resolve_follow_up(
    job_id: str,
    body: ResolveRequest,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    require_role(ctx, Role.admin)
    job = _get_job(db, ctx, job_id)
    try:
        return resolve_job(db, job, body.outcome)
    except ValueError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
