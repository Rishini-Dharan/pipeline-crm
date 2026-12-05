from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.jobs.adapters import DeliveryError
from app.models import DeliveryStatus, Membership, Role, Tenant, User, WebhookDelivery, WebhookEndpoint
from app.security import hash_password
from app.webhooks import (
    HttpWebhookSender,
    canonical_body,
    emit_event,
    process_due_deliveries,
    replay_delivery,
    sign_payload,
    verify_signature,
)

UTC = timezone.utc
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    yield session
    session.close()


class FakeSender:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def send(self, delivery, endpoint):
        self.calls.append(delivery.id)
        outcome = self.outcomes.pop(0) if self.outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _tenant_user(db):
    tenant = Tenant(name="Agency")
    user = User(name="Owner", email="o@example.com", password_hash=hash_password("supersecret1"))
    db.add_all([tenant, user])
    db.flush()
    db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.owner))
    db.commit()
    return tenant, user


def _endpoint(db, tenant, user, **kw):
    defaults = dict(
        tenant_id=tenant.id, created_by=user.id, url="https://example.com/hook",
        secret="test-secret", events=["deal.created"], is_active=True,
    )
    defaults.update(kw)
    ep = WebhookEndpoint(**defaults)
    db.add(ep)
    db.commit()
    db.refresh(ep)
    return ep


def _delivery(db, tenant, endpoint, **kw):
    defaults = dict(
        tenant_id=tenant.id, endpoint_id=endpoint.id, event_type="deal.created",
        payload={"id": "evt-1", "type": "deal.created", "tenant_id": tenant.id, "data": {"title": "X"}},
        next_attempt_at=T0 - timedelta(hours=1), max_attempts=2,
    )
    defaults.update(kw)
    d = WebhookDelivery(**defaults)
    db.add(d)
    db.commit()
    db.refresh(d)
    return d


def _process(db, sender, now=T0):
    return process_due_deliveries(db, sender, now=now, retry_base_seconds=30.0, jitter_fn=lambda cap: cap)


# --- signing -----------------------------------------------------------------

def test_sign_verify_roundtrip_tamper_and_expiry():
    body = b'{"a":1}'
    ts = 1_700_000_000
    header = sign_payload("s3cr3t", body, ts)
    assert header.startswith(f"t={ts},v1=")
    assert verify_signature("s3cr3t", body, header, now_ts=ts) is True
    assert verify_signature("s3cr3t", b'{"a":2}', header, now_ts=ts) is False  # tampered body
    assert verify_signature("wrong", body, header, now_ts=ts) is False
    assert verify_signature("s3cr3t", body, header, now_ts=ts + 301) is False  # expired
    assert verify_signature("s3cr3t", body, header, now_ts=ts + 300) is True  # boundary
    assert verify_signature("s3cr3t", body, None, now_ts=ts) is False
    assert verify_signature("s3cr3t", body, "garbage", now_ts=ts) is False


# --- real HTTP sender against a stub receiver --------------------------------

class _StubHandler(BaseHTTPRequestHandler):
    captured = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        _StubHandler.captured[self.path] = (dict(self.headers), body)
        code = {"/ok": 200, "/retry": 503, "/unknown": 500, "/reject": 400}[self.path]
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


@pytest.fixture()
def stub_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _unsaved(url):
    endpoint = WebhookEndpoint(
        id="ep-1", tenant_id="t-1", created_by="u-1", url=url,
        secret="whsec_test", events=["*"], is_active=True,
    )
    delivery = WebhookDelivery(
        id="del-123", tenant_id="t-1", endpoint_id="ep-1", event_type="deal.created",
        payload={"id": "evt-9", "type": "deal.created", "tenant_id": "t-1", "data": {"title": "Signed"}},
        next_attempt_at=T0, max_attempts=5,
    )
    return delivery, endpoint


def test_http_sender_signs_and_classifies(stub_server):
    sender = HttpWebhookSender(timeout_seconds=5)

    delivery, endpoint = _unsaved(f"{stub_server}/ok")
    assert sender.send(delivery, endpoint) == 200
    headers, body = _StubHandler.captured["/ok"]
    assert body == canonical_body(delivery.payload)
    assert headers.get("Idempotency-Key") == "del-123"
    assert headers.get("X-Pipeline-Delivery-Id") == "del-123"
    assert verify_signature("whsec_test", body, headers.get("X-Pipeline-Signature")) is True

    cases = [
        ("/retry", True, False, 503),
        ("/unknown", False, True, 500),
        ("/reject", False, False, 400),
    ]
    for path, retryable, unknown, code in cases:
        delivery, endpoint = _unsaved(f"{stub_server}{path}")
        with pytest.raises(DeliveryError) as exc:
            sender.send(delivery, endpoint)
        assert exc.value.retryable is retryable
        assert exc.value.outcome_unknown is unknown
        assert exc.value.response_code == code


# --- engine ------------------------------------------------------------------

def test_process_success_then_retry_exhaustion(db):
    tenant, user = _tenant_user(db)
    ep = _endpoint(db, tenant, user)
    delivery = _delivery(db, tenant, ep)

    sender = FakeSender([DeliveryError("HTTP 503", retryable=True, response_code=503)])
    stats = _process(db, sender)
    db.refresh(delivery)
    assert stats["retried"] == 1
    assert delivery.status == DeliveryStatus.queued
    assert delivery.response_code == 503
    from app.jobs.engine import aware
    assert aware(delivery.next_attempt_at) == T0 + timedelta(seconds=30)

    sender2 = FakeSender([DeliveryError("HTTP 503", retryable=True, response_code=503)])
    stats = _process(db, sender2, now=T0 + timedelta(seconds=30))
    db.refresh(delivery)
    assert stats["dead_letter"] == 1
    assert delivery.status == DeliveryStatus.dead_letter
    assert delivery.attempts == 2


def test_process_delivered_records_response_code(db):
    tenant, user = _tenant_user(db)
    ep = _endpoint(db, tenant, user)
    delivery = _delivery(db, tenant, ep)
    stats = _process(db, FakeSender([201]))
    db.refresh(delivery)
    assert stats["delivered"] == 1
    assert delivery.status == DeliveryStatus.delivered
    assert delivery.response_code == 201
    assert delivery.delivered_at is not None


def test_outcome_unknown_then_replay(db):
    tenant, user = _tenant_user(db)
    ep = _endpoint(db, tenant, user)
    delivery = _delivery(db, tenant, ep)

    _process(db, FakeSender([DeliveryError("HTTP 500", outcome_unknown=True, response_code=500)]))
    db.refresh(delivery)
    assert delivery.status == DeliveryStatus.needs_review

    replayed = replay_delivery(db, delivery)
    assert replayed.status == DeliveryStatus.queued
    assert replayed.attempts == 0
    assert replayed.response_code is None

    stats = _process(db, FakeSender([200]))
    db.refresh(delivery)
    assert stats["delivered"] == 1
    assert delivery.status == DeliveryStatus.delivered


def test_inactive_endpoint_dead_letters_without_sending(db):
    tenant, user = _tenant_user(db)
    ep = _endpoint(db, tenant, user, is_active=False)
    delivery = _delivery(db, tenant, ep)
    sender = FakeSender([200])
    stats = _process(db, sender)
    db.refresh(delivery)
    assert stats["dead_letter"] == 1
    assert delivery.status == DeliveryStatus.dead_letter
    assert sender.calls == []


def test_emit_event_filters_by_subscription_and_active(db):
    tenant, user = _tenant_user(db)
    _endpoint(db, tenant, user, url="https://a.example.com/hook", events=["deal.created"])
    _endpoint(db, tenant, user, url="https://b.example.com/hook", events=["*"])
    _endpoint(db, tenant, user, url="https://c.example.com/hook", events=["contact.created"])
    _endpoint(db, tenant, user, url="https://d.example.com/hook", events=["deal.created"], is_active=False)

    made = emit_event(db, tenant.id, "deal.created", {"title": "Big Deal"})
    db.commit()
    assert len(made) == 2  # subscribed+active and wildcard only
    assert made[0].payload["type"] == "deal.created"
    assert made[0].payload["data"] == {"title": "Big Deal"}
    assert db.query(WebhookDelivery).count() == 2
