import secrets

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import TenantContext, get_tenant_context, require_role
from app.jobs.engine import aware
from app.models import EVENT_TYPES, DeliveryStatus, Role, WebhookDelivery, WebhookEndpoint
from app.pagination import paginate_query
from app.schemas import (
    DeliveryRunResponse,
    Page,
    RunDueRequest,
    WebhookDeliveryOut,
    WebhookEndpointCreate,
    WebhookEndpointOut,
    WebhookEndpointUpdate,
)
from app.webhooks import get_webhook_sender, process_due_deliveries, replay_delivery

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _validate_url(url: str) -> None:
    if not url.startswith(("http://", "https://")):
        raise HTTPException(422, "url must start with http:// or https://")


def _validate_events(events: list[str]) -> None:
    unknown = [e for e in events if e != "*" and e not in EVENT_TYPES]
    if unknown:
        raise HTTPException(422, f"unknown event type(s): {unknown}; valid: {list(EVENT_TYPES)} or '*'")


def _endpoint_out(endpoint: WebhookEndpoint, *, secret: str | None = None) -> dict:
    data = WebhookEndpointOut.model_validate({
        "id": endpoint.id,
        "tenant_id": endpoint.tenant_id,
        "url": endpoint.url,
        "description": endpoint.description,
        "events": endpoint.events,
        "is_active": endpoint.is_active,
        "secret_hint": f"••••{endpoint.secret[-4:]}",
        "created_at": endpoint.created_at,
        "updated_at": endpoint.updated_at,
    }).model_dump(mode="json")
    if secret is not None:
        data["secret"] = secret
    return data


def _get_endpoint(db: Session, ctx: TenantContext, endpoint_id: str) -> WebhookEndpoint:
    endpoint = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.id == endpoint_id, WebhookEndpoint.tenant_id == ctx.tenant_id)
        .first()
    )
    if endpoint is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook endpoint not found")
    return endpoint


def _get_delivery(db: Session, ctx: TenantContext, delivery_id: str) -> WebhookDelivery:
    delivery = (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.id == delivery_id, WebhookDelivery.tenant_id == ctx.tenant_id)
        .first()
    )
    if delivery is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook delivery not found")
    return delivery


@router.post("/endpoints", status_code=status.HTTP_201_CREATED)
def create_endpoint(
    body: WebhookEndpointCreate,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    require_role(ctx, Role.admin)
    _validate_url(body.url)
    _validate_events(body.events)
    secret = secrets.token_urlsafe(32)
    endpoint = WebhookEndpoint(
        tenant_id=ctx.tenant_id,
        created_by=ctx.user.id,
        url=body.url,
        description=body.description,
        secret=secret,
        events=list(body.events),
    )
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return JSONResponse(status_code=201, content=_endpoint_out(endpoint, secret=secret))


@router.get("/endpoints", response_model=Page)
def list_endpoints(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(WebhookEndpoint).filter(WebhookEndpoint.tenant_id == ctx.tenant_id)
    total = q.with_entities(func.count(WebhookEndpoint.id)).scalar()
    rows = q.order_by(WebhookEndpoint.created_at, WebhookEndpoint.id).offset(offset).limit(limit).all()
    return paginate_query([_endpoint_out(e) for e in rows], total=total, limit=limit, offset=offset)


@router.get("/endpoints/{endpoint_id}")
def get_endpoint(endpoint_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _endpoint_out(_get_endpoint(db, ctx, endpoint_id))


@router.patch("/endpoints/{endpoint_id}")
def update_endpoint(
    endpoint_id: str,
    body: WebhookEndpointUpdate,
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    require_role(ctx, Role.admin)
    endpoint = _get_endpoint(db, ctx, endpoint_id)
    data = body.model_dump(exclude_unset=True)
    if "url" in data:
        _validate_url(data["url"])
    if "events" in data:
        _validate_events(data["events"])
    for field, value in data.items():
        setattr(endpoint, field, value)
    db.commit()
    db.refresh(endpoint)
    return _endpoint_out(endpoint)


@router.delete("/endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_endpoint(endpoint_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    require_role(ctx, Role.admin)
    endpoint = _get_endpoint(db, ctx, endpoint_id)
    db.delete(endpoint)
    db.commit()


@router.post("/deliveries/run-due", response_model=DeliveryRunResponse)
def run_due_deliveries(
    body: RunDueRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
    sender=Depends(get_webhook_sender),
):
    """Process due deliveries synchronously (worker loop does this when enabled)."""
    require_role(ctx, Role.admin)
    settings = get_settings()
    return process_due_deliveries(
        db, sender,
        now=aware(body.now) if body and body.now else None,
        batch_size=settings.jobs_batch_size,
        retry_base_seconds=settings.retry_base_seconds,
        visibility_seconds=settings.jobs_visibility_seconds,
    )


@router.get("/deliveries", response_model=Page)
def list_deliveries(
    delivery_status: DeliveryStatus | None = Query(default=None, alias="status"),
    endpoint_id: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
):
    q = db.query(WebhookDelivery).filter(WebhookDelivery.tenant_id == ctx.tenant_id)
    if delivery_status is not None:
        q = q.filter(WebhookDelivery.status == delivery_status)
    if endpoint_id:
        q = q.filter(WebhookDelivery.endpoint_id == endpoint_id)
    if event_type:
        q = q.filter(WebhookDelivery.event_type == event_type)
    total = q.with_entities(func.count(WebhookDelivery.id)).scalar()
    rows = q.order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id).offset(offset).limit(limit).all()
    return paginate_query(
        [WebhookDeliveryOut.model_validate(d) for d in rows], total=total, limit=limit, offset=offset
    )


@router.get("/deliveries/{delivery_id}", response_model=WebhookDeliveryOut)
def get_delivery(delivery_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    return _get_delivery(db, ctx, delivery_id)


@router.post("/deliveries/{delivery_id}/replay", response_model=WebhookDeliveryOut)
def replay(delivery_id: str, db: Session = Depends(get_db), ctx: TenantContext = Depends(get_tenant_context)):
    require_role(ctx, Role.admin)
    delivery = _get_delivery(db, ctx, delivery_id)
    try:
        return replay_delivery(db, delivery)
    except ValueError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
