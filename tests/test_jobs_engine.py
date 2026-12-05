from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.jobs.adapters import DeliveryError
from app.jobs.engine import (
    aware,
    backoff_seconds,
    process_due_jobs,
    recover_stuck,
    resolve_job,
)
from app.models import Channel, FollowUpJob, JobStatus, Membership, Role, Tenant, User
from app.security import hash_password

UTC = timezone.utc
MON_10AM = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # Monday
SAT_NOON = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)  # Saturday


class FakeAdapter:
    """Pops scripted outcomes: 'ok' or an Exception instance to raise."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def send(self, job):
        self.calls.append(job.id)
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if isinstance(outcome, Exception):
            raise outcome


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    session = factory()
    yield session
    session.close()


def make_job(db, **overrides):
    tenant = Tenant(name="Agency")
    user = User(name="Owner", email="o@example.com", password_hash=hash_password("supersecret1"))
    db.add_all([tenant, user])
    db.flush()
    db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.owner))
    kwargs = dict(
        tenant_id=tenant.id,
        created_by=user.id,
        channel=Channel.dry_run,
        template_key="follow_up_1",
        recipient="lead@example.com",
        payload={"hello": "world"},
        recipient_timezone="UTC",
        scheduled_at=MON_10AM - timedelta(hours=1),
        next_attempt_at=MON_10AM - timedelta(hours=1),
        max_attempts=3,
    )
    kwargs.update(overrides)
    job = FollowUpJob(**kwargs)
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def process(db, adapter, now=MON_10AM, **kw):
    kw.setdefault("retry_base_seconds", 30.0)
    kw.setdefault("jitter_fn", lambda cap: cap)
    return process_due_jobs(db, {"dry_run": adapter, "webhook": adapter}, now=now, **kw)


def test_success_marks_sent(db):
    job = make_job(db)
    adapter = FakeAdapter(["ok"])
    stats = process(db, adapter)
    db.refresh(job)
    assert stats["sent"] == 1 and stats["processed"] == 1
    assert job.status == JobStatus.sent
    assert job.attempts == 1
    assert aware(job.sent_at) == MON_10AM
    assert job.intent_at is not None


def test_retryable_failure_backs_off_then_exhausts_to_dead_letter(db):
    job = make_job(db, max_attempts=2)
    adapter = FakeAdapter([
        DeliveryError("connect failed", retryable=True),
        DeliveryError("connect failed", retryable=True),
    ])
    stats = process(db, adapter)
    db.refresh(job)
    assert stats["retried"] == 1
    assert job.status == JobStatus.pending
    assert job.attempts == 1
    assert aware(job.next_attempt_at) == MON_10AM + timedelta(seconds=30)

    # Not due yet at +29s: untouched.
    stats = process(db, adapter, now=MON_10AM + timedelta(seconds=29))
    assert stats["processed"] == 0
    assert len(adapter.calls) == 1

    # Due at +30s, second failure exhausts attempts -> dead letter.
    stats = process(db, adapter, now=MON_10AM + timedelta(seconds=30))
    db.refresh(job)
    assert stats["dead_letter"] == 1
    assert job.status == JobStatus.dead_letter
    assert job.attempts == 2
    assert aware(job.dead_at) == MON_10AM + timedelta(seconds=30)
    assert "connect failed" in job.last_error


def test_outcome_unknown_goes_to_needs_review_and_is_never_resent(db):
    job = make_job(db)
    adapter = FakeAdapter([DeliveryError("read timeout", outcome_unknown=True), "ok"])
    stats = process(db, adapter)
    db.refresh(job)
    assert stats["needs_review"] == 1
    assert job.status == JobStatus.needs_review

    # Re-processing must not resend it.
    process(db, adapter)
    assert len(adapter.calls) == 1

    # Human says it never landed: refund the attempt, requeue, now it sends.
    resolve_job(db, job, "unsent")
    assert job.status == JobStatus.pending
    assert job.attempts == 0
    stats = process(db, adapter)
    db.refresh(job)
    assert stats["sent"] == 1
    assert job.status == JobStatus.sent
    assert len(adapter.calls) == 2


def test_definitive_rejection_dead_letters_immediately(db):
    job = make_job(db)
    adapter = FakeAdapter([DeliveryError("HTTP 400: rejected")])
    stats = process(db, adapter)
    db.refresh(job)
    assert stats["dead_letter"] == 1
    assert job.status == JobStatus.dead_letter
    assert job.attempts == 1
    assert len(adapter.calls) == 1


def test_business_hours_weekend_defers_without_burning_attempt(db):
    job = make_job(db, scheduled_at=SAT_NOON - timedelta(hours=1), next_attempt_at=SAT_NOON - timedelta(hours=1))
    adapter = FakeAdapter(["ok"])
    stats = process(db, adapter, now=SAT_NOON)
    db.refresh(job)
    assert stats["deferred"] == 1
    assert stats["sent"] == 0
    assert adapter.calls == []
    assert job.status == JobStatus.pending
    assert job.attempts == 0
    assert job.defer_count == 1
    # Saturday -> Monday 09:00 UTC.
    assert aware(job.next_attempt_at) == datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def test_business_hours_fixed_offset_timezone(db):
    # Mon 02:00Z is Mon 07:30 at +05:30 -> deferred to 09:00 local = 03:30Z.
    job = make_job(
        db,
        recipient_timezone="+05:30",
        scheduled_at=SAT_NOON,
        next_attempt_at=SAT_NOON,
    )
    now = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)
    stats = process(db, FakeAdapter(["ok"]), now=now)
    db.refresh(job)
    assert stats["deferred"] == 1
    assert aware(job.next_attempt_at) == datetime(2026, 12, 7, 3, 30, tzinfo=UTC)


def test_crash_after_intent_leaves_sending_then_recovers_to_needs_review(db):
    job = make_job(db)
    adapter = FakeAdapter([RuntimeError("boom: worker died")])
    with pytest.raises(RuntimeError):
        process(db, adapter)
    db.refresh(job)
    # Write-ahead intent was committed before the send attempt.
    assert job.status == JobStatus.sending
    assert job.attempts == 1
    assert job.intent_at is not None

    recovered = recover_stuck(db, MON_10AM + timedelta(seconds=601), visibility_seconds=600)
    db.refresh(job)
    assert recovered == 1
    assert job.status == JobStatus.needs_review
    assert len(adapter.calls) == 1  # never auto-resent


def test_invalid_timezone_dead_letters(db):
    job = make_job(db, recipient_timezone="Mars/Olympus")
    stats = process(db, FakeAdapter(["ok"]))
    db.refresh(job)
    assert stats["dead_letter"] == 1
    assert job.status == JobStatus.dead_letter


def test_backoff_caps_at_3600():
    assert backoff_seconds(1, 30.0, jitter_fn=lambda cap: cap) == 30.0
    assert backoff_seconds(2, 30.0, jitter_fn=lambda cap: cap) == 60.0
    assert backoff_seconds(20, 30.0, jitter_fn=lambda cap: cap) == 3600.0
