"""Outbound webhooks (M4): transactional-outbox emission, HMAC-signed delivery.

emit_event() inserts WebhookDelivery rows in the caller's transaction, so an
event is never lost between the domain commit and an enqueue step. Sending
reuses the M2 retry taxonomy (see app/jobs/adapters.py): retry only what
provably never landed; read-timeouts/5xx are outcome-unknown -> needs_review
and only a human replay can resend them. Receivers should dedupe on the
X-Pipeline-Delivery-Id / Idempotency-Key header (stable across retries).
"""

import hashlib
import hmac
import json
import socket
import time
import urllib.error
import urllib.request
import uuid
from datetime import timedelta

from sqlalchemy.orm import Session

from app.jobs.adapters import DeliveryError
from app.jobs.engine import aware, backoff_seconds, utcnow
from app.models import DeliveryStatus, WebhookDelivery, WebhookEndpoint

SIGNATURE_HEADER = "X-Pipeline-Signature"


def canonical_body(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def sign_payload(secret: str, body: bytes, timestamp: int) -> str:
    signed = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_signature(secret: str, body: bytes, header: str | None,
                     tolerance_seconds: int = 300, now_ts: int | None = None) -> bool:
    """Receiver-side verification helper (also documented in the README)."""
    if not header:
        return False
    parts = {}
    for piece in header.split(","):
        key, _, value = piece.strip().partition("=")
        parts[key.strip()] = value.strip()
    ts_raw, their_sig = parts.get("t"), parts.get("v1")
    if not ts_raw or not their_sig:
        return False
    try:
        ts = int(ts_raw)
    except ValueError:
        return False
    now = int(time.time()) if now_ts is None else now_ts
    if abs(now - ts) > tolerance_seconds:
        return False
    expected = sign_payload(secret, body, ts)
    return hmac.compare_digest(expected, f"t={ts},v1={their_sig}")


def emit_event(db: Session, tenant_id: str, event_type: str, data: dict) -> list[WebhookDelivery]:
    """Queue a delivery per subscribed active endpoint. Caller owns the
    transaction — call before commit so event + domain change land together."""
    endpoints = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.tenant_id == tenant_id, WebhookEndpoint.is_active.is_(True))
        .all()
    )
    deliveries: list[WebhookDelivery] = []
    now = utcnow()
    for endpoint in endpoints:
        events = endpoint.events or []
        if "*" not in events and event_type not in events:
            continue
        payload = {
            "id": str(uuid.uuid4()),
            "type": event_type,
            "created_at": now.isoformat(),
            "tenant_id": tenant_id,
            "data": data,
        }
        delivery = WebhookDelivery(
            tenant_id=tenant_id,
            endpoint_id=endpoint.id,
            event_type=event_type,
            payload=payload,
            next_attempt_at=now,
        )
        db.add(delivery)
        deliveries.append(delivery)
    return deliveries


class HttpWebhookSender:
    """POSTs the canonical payload with a `t=...,v1=...` HMAC signature.
    Returns the HTTP status on 2xx; raises DeliveryError (M2 taxonomy) otherwise."""

    def __init__(self, timeout_seconds: float = 10.0):
        self.timeout_seconds = timeout_seconds

    def send(self, delivery: WebhookDelivery, endpoint: WebhookEndpoint) -> int:
        body = canonical_body(delivery.payload)
        req = urllib.request.Request(endpoint.url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header(SIGNATURE_HEADER, sign_payload(endpoint.secret, body, int(time.time())))
        req.add_header("X-Pipeline-Event-Type", delivery.event_type)
        req.add_header("X-Pipeline-Delivery-Id", delivery.id)
        req.add_header("Idempotency-Key", delivery.id)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                resp.read()
                return resp.status
        except urllib.error.HTTPError as e:
            code = e.code
            if code in (429, 503):
                raise DeliveryError(f"HTTP {code}: retryable", retryable=True, response_code=code) from e
            if 500 <= code < 600:
                raise DeliveryError(f"HTTP {code}: outcome unknown", outcome_unknown=True, response_code=code) from e
            raise DeliveryError(f"HTTP {code}: definitively rejected", response_code=code) from e
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, (ConnectionRefusedError, socket.gaierror, TimeoutError)):
                raise DeliveryError(f"connect failed ({reason!r}): provably not delivered", retryable=True) from e
            raise DeliveryError(f"URL error ({reason!r}): outcome unknown", outcome_unknown=True) from e
        except (TimeoutError, socket.timeout) as e:
            raise DeliveryError(f"read timeout: outcome unknown ({e!r})", outcome_unknown=True) from e
        except ValueError as e:
            raise DeliveryError(f"invalid endpoint URL: {e!r}") from e


def get_webhook_sender() -> HttpWebhookSender:
    """DI provider (tests override this)."""
    return HttpWebhookSender()


def process_due_deliveries(
    db: Session,
    sender,
    now=None,
    *,
    batch_size: int = 10,
    retry_base_seconds: float = 30.0,
    jitter_fn=None,
    visibility_seconds: int = 600,
) -> dict:
    now = aware(now) or utcnow()
    stats = {"processed": 0, "delivered": 0, "retried": 0, "dead_letter": 0,
             "needs_review": 0, "recovered": 0}

    # Crash recovery, same write-ahead semantics as follow-up jobs.
    cutoff = now - timedelta(seconds=visibility_seconds)
    stuck = db.query(WebhookDelivery).filter(WebhookDelivery.status == DeliveryStatus.sending).all()
    for d in stuck:
        if aware(d.intent_at) is not None and aware(d.intent_at) < cutoff:
            d.status = DeliveryStatus.needs_review
            d.last_error = "outcome unknown: sending intent expired (worker crash?)"
            stats["recovered"] += 1
    if stats["recovered"]:
        db.commit()

    candidates = (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.status == DeliveryStatus.queued)
        .order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id)
        .limit(batch_size * 5)
        .all()
    )
    for delivery in candidates:
        if stats["processed"] >= batch_size:
            break
        if aware(delivery.next_attempt_at) > now:
            continue
        db.refresh(delivery)
        if delivery.status != DeliveryStatus.queued:
            continue
        endpoint = db.get(WebhookEndpoint, delivery.endpoint_id)
        if endpoint is None or not endpoint.is_active:
            delivery.status = DeliveryStatus.dead_letter
            delivery.last_error = "endpoint missing or inactive"
            delivery.dead_at = now
            db.commit()
            stats["processed"] += 1
            stats["dead_letter"] += 1
            continue

        claimed = (
            db.query(WebhookDelivery)
            .filter(WebhookDelivery.id == delivery.id, WebhookDelivery.status == DeliveryStatus.queued)
            .update(
                {"status": DeliveryStatus.sending,
                 "attempts": WebhookDelivery.attempts + 1, "intent_at": now},
                synchronize_session=False,
            )
        )
        db.commit()
        if claimed != 1:
            continue
        stats["processed"] += 1
        db.refresh(delivery)

        try:
            code = sender.send(delivery, endpoint)
        except DeliveryError as e:
            delivery.last_error = f"{type(e).__name__}: {e}"[:2000]
            if getattr(e, "response_code", None) is not None:
                delivery.response_code = e.response_code
            if e.outcome_unknown:
                delivery.status = DeliveryStatus.needs_review
                stats["needs_review"] += 1
            elif e.retryable and delivery.attempts < delivery.max_attempts:
                delivery.status = DeliveryStatus.queued
                delay = backoff_seconds(delivery.attempts, retry_base_seconds, jitter_fn)
                delivery.next_attempt_at = now + timedelta(seconds=delay)
                stats["retried"] += 1
            else:
                delivery.status = DeliveryStatus.dead_letter
                delivery.dead_at = now
                stats["dead_letter"] += 1
            db.commit()
            continue
        # Unexpected exceptions propagate: delivery stays `sending` with intent
        # recorded, ready for the recovery sweep above.

        delivery.status = DeliveryStatus.delivered
        delivery.response_code = code
        delivery.delivered_at = now
        delivery.last_error = None
        db.commit()
        stats["delivered"] += 1
    return stats


def replay_delivery(db: Session, delivery: WebhookDelivery) -> WebhookDelivery:
    """Human redelivery: only dead_letter/needs_review can be replayed. Resets the
    attempt budget — for needs_review this is the explicit 'resend it' override."""
    if delivery.status not in (DeliveryStatus.dead_letter, DeliveryStatus.needs_review):
        raise ValueError("only dead_letter or needs_review deliveries can be replayed")
    delivery.status = DeliveryStatus.queued
    delivery.attempts = 0
    delivery.intent_at = None
    delivery.dead_at = None
    delivery.delivered_at = None
    delivery.response_code = None
    delivery.last_error = None
    delivery.next_attempt_at = utcnow()
    db.commit()
    db.refresh(delivery)
    return delivery
