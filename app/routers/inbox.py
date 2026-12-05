from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import TenantContext, get_tenant_context, require_role
from app.jobs.engine import utcnow
from app.models import Channel, Contact, FollowUpJob, InboxMessage, Role
from app.pagination import paginate_query
from app.schemas import InboxMessageCreate, InboxMessageOut, InboxReviewRequest, Page
from app.triage import CATEGORIES, get_triage_classifier

router = APIRouter(prefix="/inbox", tags=["inbox"])


def _get_message(db: Session, ctx: TenantContext, message_id: str) -> InboxMessage:
    msg = (
        db.query(InboxMessage)
        .filter(InboxMessage.id == message_id, InboxMessage.tenant_id == ctx.tenant_id)
        .first()
    )
    if msg is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Inbox message not found")
    return msg


@router.post("/messages", response_model=InboxMessageOut, status_code=status.HTTP_201_CREATED)
def ingest_message(
    body: InboxMessageCreate,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
    classifier=Depends(get_triage_classifier),
):
    contact = None
    if body.contact_id is not None:
        contact = db.query(Contact).filter(
            Contact.id == body.contact_id, Contact.tenant_id == ctx.tenant_id
        ).first()
        if contact is None:
            raise HTTPException(422, "contact_id does not exist in this tenant")

    result = classifier.classify(body.subject, body.body)
    msg = InboxMessage(
        tenant_id=ctx.tenant_id,
        contact_id=body.contact_id,
        created_by=ctx.user.id,
        from_address=body.from_address,
        subject=body.subject,
        body=body.body,
        category=result.category,
        confidence=result.confidence,
        reasons=result.reasons,
        needs_review=result.needs_review,
        status="needs_review" if result.needs_review else "auto_sorted",
    )
    db.add(msg)
    db.flush()

    if result.category == "sales_inquiry" and not result.needs_review:
        # Confident sales intent: queue an M2 follow-up immediately.
        # NOTE: parenthesize the fallback — a bare `a or b if cond else c` parses
        # as `(a or b) if cond else c`.
        recipient = (
            body.from_address
            or (contact.email if contact is not None else None)
            or (f"contact:{body.contact_id}" if body.contact_id else "unknown")
        )
        db.add(FollowUpJob(
            tenant_id=ctx.tenant_id,
            contact_id=body.contact_id,
            created_by=ctx.user.id,
            channel=Channel.dry_run,
            template_key="sales_inquiry_follow_up",
            recipient=recipient,
            payload={"message_id": msg.id, "category": result.category, "confidence": result.confidence},
            idempotency_key=f"inbox-{msg.id}-followup",
            recipient_timezone="UTC",
            scheduled_at=utcnow(),
            next_attempt_at=utcnow(),
        ))
    db.commit()
    db.refresh(msg)
    return msg


@router.get("/messages", response_model=Page)
def list_messages(
    msg_status: str | None = Query(default=None, alias="status"),
    category: str | None = Query(default=None),
    needs_review: bool | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(InboxMessage).filter(InboxMessage.tenant_id == ctx.tenant_id)
    if msg_status:
        q = q.filter(InboxMessage.status == msg_status)
    if category:
        q = q.filter(InboxMessage.category == category)
    if needs_review is not None:
        q = q.filter(InboxMessage.needs_review.is_(needs_review))
    total = q.with_entities(func.count(InboxMessage.id)).scalar()
    rows = q.order_by(InboxMessage.created_at.desc(), InboxMessage.id.desc()).offset(offset).limit(limit).all()
    return paginate_query([InboxMessageOut.model_validate(m) for m in rows], total=total, limit=limit, offset=offset)


@router.get("/messages/{message_id}", response_model=InboxMessageOut)
def get_message(message_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_message(db, ctx, message_id)


@router.post("/messages/{message_id}/review", response_model=InboxMessageOut)
def review_message(
    message_id: str,
    body: InboxReviewRequest,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    require_role(ctx, Role.admin)
    msg = _get_message(db, ctx, message_id)
    if msg.status == "reviewed":
        raise HTTPException(status.HTTP_409_CONFLICT, "message already reviewed")
    final = body.category_override or msg.category
    if final not in CATEGORIES:
        raise HTTPException(422, f"unknown category {final!r}; valid: {list(CATEGORIES)}")
    msg.final_category = final
    msg.status = "reviewed"
    msg.needs_review = False
    msg.reviewed_by = ctx.user.id
    msg.reviewed_at = utcnow()
    db.commit()
    db.refresh(msg)
    return msg
