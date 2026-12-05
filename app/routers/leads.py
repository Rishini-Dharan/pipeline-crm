from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import TenantContext, get_tenant_context, require_role
from app.jobs.engine import utcnow
from app.models import Band, Channel, Contact, FollowUpJob, LeadScore, Role
from app.pagination import paginate_query
from app.scoring import get_lead_scorer
from app.schemas import LeadScoreCreate, LeadScoreOut, Page

router = APIRouter(prefix="/lead-scores", tags=["lead-scores"])


def _get_contact(db: Session, ctx: TenantContext, contact_id: str) -> Contact:
    contact = (
        db.query(Contact)
        .filter(Contact.id == contact_id, Contact.tenant_id == ctx.tenant_id)
        .first()
    )
    if contact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contact not found")
    return contact


def _get_score(db: Session, ctx: TenantContext, score_id: str) -> LeadScore:
    row = (
        db.query(LeadScore)
        .filter(LeadScore.id == score_id, LeadScore.tenant_id == ctx.tenant_id)
        .first()
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lead score not found")
    return row


@router.post("", response_model=LeadScoreOut, status_code=status.HTTP_201_CREATED)
def create_lead_score(
    body: LeadScoreCreate,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
    scorer=Depends(get_lead_scorer),
):
    require_role(ctx, Role.admin)
    contact = _get_contact(db, ctx, body.contact_id)
    result = scorer.score(db, contact)
    row = LeadScore(
        tenant_id=ctx.tenant_id,
        contact_id=contact.id,
        created_by=ctx.user.id,
        scorer=getattr(scorer, "name", "rules_v1"),
        score=result.score,
        band=result.band,
        reasons=result.reasons,
        signals=result.signals,
        needs_review=result.needs_review,
    )
    db.add(row)
    db.flush()
    if result.band == Band.hot:
        # Hot leads get an immediate follow-up job on the M2 engine.
        db.add(FollowUpJob(
            tenant_id=ctx.tenant_id,
            contact_id=contact.id,
            created_by=ctx.user.id,
            channel=Channel.dry_run,
            template_key="hot_lead_follow_up",
            recipient=contact.email or contact.phone or f"contact:{contact.id}",
            payload={"contact_id": contact.id, "score": result.score, "band": result.band.value},
            idempotency_key=f"lead-{contact.id}-score-{row.id}",
            recipient_timezone="UTC",
            scheduled_at=utcnow(),
            next_attempt_at=utcnow(),
        ))
    db.commit()
    db.refresh(row)
    return row


@router.get("/latest", response_model=LeadScoreOut)
def latest_lead_score(
    contact_id: str = Query(...),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    contact = _get_contact(db, ctx, contact_id)
    row = (
        db.query(LeadScore)
        .filter(LeadScore.contact_id == contact.id, LeadScore.tenant_id == ctx.tenant_id)
        .order_by(LeadScore.created_at.desc(), LeadScore.id.desc())
        .first()
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no score computed for this contact yet")
    return row


@router.get("", response_model=Page)
def list_lead_scores(
    contact_id: str | None = Query(default=None),
    band: Band | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(LeadScore).filter(LeadScore.tenant_id == ctx.tenant_id)
    if contact_id:
        q = q.filter(LeadScore.contact_id == contact_id)
    if band is not None:
        q = q.filter(LeadScore.band == band)
    total = q.with_entities(func.count(LeadScore.id)).scalar()
    rows = q.order_by(LeadScore.created_at.desc(), LeadScore.id.desc()).offset(offset).limit(limit).all()
    return paginate_query([LeadScoreOut.model_validate(r) for r in rows], total=total, limit=limit, offset=offset)


@router.get("/{score_id}", response_model=LeadScoreOut)
def get_lead_score(score_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_score(db, ctx, score_id)


@router.post("/{score_id}/review", response_model=LeadScoreOut)
def review_lead_score(score_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    """Human sign-off for a near-boundary score."""
    require_role(ctx, Role.admin)
    row = _get_score(db, ctx, score_id)
    if row.reviewed_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "lead score already reviewed")
    row.needs_review = False
    row.reviewed_by = ctx.user.id
    row.reviewed_at = utcnow()
    db.commit()
    db.refresh(row)
    return row
