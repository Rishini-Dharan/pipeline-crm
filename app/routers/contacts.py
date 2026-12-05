from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import TenantContext, get_tenant_context
from app.models import Contact
from app.pagination import paginate_query
from app.schemas import ContactCreate, ContactOut, ContactUpdate, Page
from app.webhooks import emit_event

router = APIRouter(prefix="/contacts", tags=["contacts"])


def _get_contact(db: Session, ctx: TenantContext, contact_id: str) -> Contact:
    # Tenant filter is part of the lookup: another tenant's contact is simply "not found",
    # so ids cannot be probed across tenants.
    contact = (
        db.query(Contact)
        .filter(Contact.id == contact_id, Contact.tenant_id == ctx.tenant_id)
        .first()
    )
    if contact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contact not found")
    return contact


def _email_taken(db: Session, tenant_id: str, email: str | None, exclude_id: str | None = None) -> bool:
    if email is None:
        return False
    q = db.query(Contact).filter(Contact.tenant_id == tenant_id, Contact.email == email.lower())
    if exclude_id:
        q = q.filter(Contact.id != exclude_id)
    return q.first() is not None


@router.post("", response_model=ContactOut, status_code=status.HTTP_201_CREATED)
def create_contact(body: ContactCreate, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    email = body.email.lower() if body.email else None
    if _email_taken(db, ctx.tenant_id, email):
        raise HTTPException(status.HTTP_409_CONFLICT, "A contact with this email already exists in this tenant")
    contact = Contact(
        tenant_id=ctx.tenant_id, created_by=ctx.user.id,
        name=body.name, email=email, phone=body.phone, company=body.company, notes=body.notes,
    )
    db.add(contact)
    db.flush()
    emit_event(db, ctx.tenant_id, "contact.created", ContactOut.model_validate(contact).model_dump(mode="json"))
    db.commit()
    db.refresh(contact)
    return contact


@router.get("", response_model=Page)
def list_contacts(
    search: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(Contact).filter(Contact.tenant_id == ctx.tenant_id)
    if search:
        like = f"%{search}%"
        q = q.filter(or_(Contact.name.ilike(like), Contact.email.ilike(like), Contact.company.ilike(like)))
    total = q.with_entities(func.count(Contact.id)).scalar()
    rows = q.order_by(Contact.created_at, Contact.id).offset(offset).limit(limit).all()
    return paginate_query([ContactOut.model_validate(c) for c in rows], total=total, limit=limit, offset=offset)


@router.get("/{contact_id}", response_model=ContactOut)
def get_contact(contact_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_contact(db, ctx, contact_id)


@router.patch("/{contact_id}", response_model=ContactOut)
def update_contact(
    contact_id: str, body: ContactUpdate,
    db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context),
):
    contact = _get_contact(db, ctx, contact_id)
    data = body.model_dump(exclude_unset=True)
    if "email" in data and data["email"] is not None:
        data["email"] = data["email"].lower()
        if _email_taken(db, ctx.tenant_id, data["email"], exclude_id=contact.id):
            raise HTTPException(status.HTTP_409_CONFLICT, "A contact with this email already exists in this tenant")
    for field, value in data.items():
        setattr(contact, field, value)
    db.commit()
    db.refresh(contact)
    return contact


@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_contact(contact_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    contact = _get_contact(db, ctx, contact_id)
    db.delete(contact)
    db.commit()
