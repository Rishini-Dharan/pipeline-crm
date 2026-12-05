from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import TenantContext, get_tenant_context
from app.models import Contact, Deal, Stage
from app.pagination import paginate_query
from app.schemas import DealCreate, DealOut, DealUpdate, Page
from app.webhooks import emit_event

router = APIRouter(prefix="/deals", tags=["deals"])


def _get_deal(db: Session, ctx: TenantContext, deal_id: str) -> Deal:
    deal = db.query(Deal).filter(Deal.id == deal_id, Deal.tenant_id == ctx.tenant_id).first()
    if deal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Deal not found")
    return deal


def _check_contact(db: Session, ctx: TenantContext, contact_id: str | None) -> None:
    if contact_id is None:
        return
    exists = (
        db.query(Contact)
        .filter(Contact.id == contact_id, Contact.tenant_id == ctx.tenant_id)
        .first()
    )
    if exists is None:
        # Literal 422: the named constant was renamed across Starlette versions.
        raise HTTPException(422, "contact_id does not exist in this tenant")


@router.post("", response_model=DealOut, status_code=status.HTTP_201_CREATED)
def create_deal(body: DealCreate, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    _check_contact(db, ctx, body.contact_id)
    deal = Deal(
        tenant_id=ctx.tenant_id, created_by=ctx.user.id,
        title=body.title, contact_id=body.contact_id, stage=body.stage, value_cents=body.value_cents,
    )
    db.add(deal)
    db.flush()
    emit_event(db, ctx.tenant_id, "deal.created", DealOut.model_validate(deal).model_dump(mode="json"))
    db.commit()
    db.refresh(deal)
    return deal


@router.get("", response_model=Page)
def list_deals(
    stage: Stage | None = Query(default=None),
    contact_id: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(Deal).filter(Deal.tenant_id == ctx.tenant_id)
    if stage is not None:
        q = q.filter(Deal.stage == stage)
    if contact_id:
        q = q.filter(Deal.contact_id == contact_id)
    if search:
        q = q.filter(Deal.title.ilike(f"%{search}%"))
    total = q.with_entities(func.count(Deal.id)).scalar()
    rows = q.order_by(Deal.created_at, Deal.id).offset(offset).limit(limit).all()
    return paginate_query([DealOut.model_validate(d) for d in rows], total=total, limit=limit, offset=offset)


@router.get("/{deal_id}", response_model=DealOut)
def get_deal(deal_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_deal(db, ctx, deal_id)


@router.patch("/{deal_id}", response_model=DealOut)
def update_deal(
    deal_id: str, body: DealUpdate,
    db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context),
):
    deal = _get_deal(db, ctx, deal_id)
    if body.version != deal.version:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Stale version: client sent {body.version}, current is {deal.version}",
        )
    data = body.model_dump(exclude_unset=True)
    data.pop("version", None)
    if "contact_id" in data:
        _check_contact(db, ctx, data["contact_id"])
    previous_stage = deal.stage
    for field, value in data.items():
        setattr(deal, field, value)
    deal.version += 1
    if deal.stage != previous_stage:
        emit_event(db, ctx.tenant_id, "deal.stage_changed", {
            **DealOut.model_validate(deal).model_dump(mode="json"),
            "previous_stage": previous_stage.value,
        })
    db.commit()
    db.refresh(deal)
    return deal


@router.delete("/{deal_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_deal(deal_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    deal = _get_deal(db, ctx, deal_id)
    db.delete(deal)
    db.commit()
