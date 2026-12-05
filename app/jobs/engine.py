"""Follow-up job engine: claim, write-ahead intent, send, classify failure.

Queue storage is Postgres itself (the follow_up_jobs table) rather than a separate
broker: claiming is an atomic conditional UPDATE (pending -> sending), which is
race-safe with any number of workers and needs no extra infrastructure at this
scale. The trade-off vs Redis/Celery is throughput headroom, not correctness —
the adapter/engine split keeps a broker swap possible later.
"""

import random
import re
import sys
import threading
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.jobs.adapters import DeliveryError
from app.models import FollowUpJob, JobStatus

BUSINESS_START = time(9, 0)
BUSINESS_END = time(17, 0)
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; Postgres returns aware. Normalize to aware UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def parse_timezone(name: str):
    """IANA name, 'UTC', or fixed offset like '+05:30' / '-0500'. Raises ValueError."""
    cleaned = (name or "UTC").strip()
    if cleaned.upper() in ("UTC", "Z"):
        return timezone.utc
    m = _OFFSET_RE.match(cleaned)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        return timezone(sign * delta)
    try:
        return ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"invalid timezone: {name!r}") from e


def _local(dt: datetime, tz) -> datetime:
    return aware(dt).astimezone(tz)


def in_business_hours(local_dt: datetime) -> bool:
    return local_dt.weekday() < 5 and BUSINESS_START <= local_dt.time() < BUSINESS_END


def next_window_start(now: datetime, tz) -> datetime:
    """Next Mon-Fri 09:00 in tz at or after now (assumes now is out of hours)."""
    local = _local(now, tz)
    candidate = local.replace(hour=9, minute=0, second=0, microsecond=0)
    if local.weekday() < 5 and local.time() < BUSINESS_START:
        return candidate
    candidate += timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    return candidate


def backoff_seconds(attempt: int, base_seconds: float, jitter_fn=None) -> float:
    """Full-jitter exponential backoff: uniform(0, min(cap, 3600)), cap=base*2^(attempt-1)."""
    cap = min(base_seconds * (2 ** (attempt - 1)), 3600.0)
    return jitter_fn(cap) if jitter_fn else random.uniform(0, cap)


def recover_stuck(db: Session, now: datetime, visibility_seconds: int) -> int:
    """Sending jobs whose intent is older than the visibility timeout are assumed
    crashed mid-send: outcome unknown -> needs_review (never guessed, never resent)."""
    cutoff = aware(now) - timedelta(seconds=visibility_seconds)
    stuck = db.query(FollowUpJob).filter(FollowUpJob.status == JobStatus.sending).all()
    recovered = 0
    for job in stuck:
        if aware(job.intent_at) is not None and aware(job.intent_at) < cutoff:
            job.status = JobStatus.needs_review
            job.last_error = "outcome unknown: sending intent expired (worker crash?)"
            recovered += 1
    if recovered:
        db.commit()
    return recovered


def process_due_jobs(
    db: Session,
    adapters: dict,
    now: datetime | None = None,
    *,
    batch_size: int = 10,
    retry_base_seconds: float = 30.0,
    jitter_fn=None,
    visibility_seconds: int = 600,
) -> dict:
    now = aware(now) or utcnow()
    stats = {"processed": 0, "sent": 0, "retried": 0, "dead_letter": 0,
             "needs_review": 0, "deferred": 0, "recovered": 0}
    stats["recovered"] = recover_stuck(db, now, visibility_seconds)

    candidates = (
        db.query(FollowUpJob)
        .filter(FollowUpJob.status == JobStatus.pending)
        .order_by(FollowUpJob.next_attempt_at, FollowUpJob.id)
        .limit(batch_size * 5)
        .all()
    )
    for job in candidates:
        if stats["processed"] >= batch_size:
            break
        if aware(job.next_attempt_at) > now:
            continue
        # Refresh identity: a previous iteration's commit may have expired state.
        db.refresh(job)
        if job.status != JobStatus.pending:
            continue

        try:
            tz = parse_timezone(job.recipient_timezone)
        except ValueError as e:
            job.status = JobStatus.dead_letter
            job.last_error = str(e)
            job.dead_at = now
            db.commit()
            stats["processed"] += 1
            stats["dead_letter"] += 1
            continue

        if not in_business_hours(_local(now, tz)):
            # Normalize to UTC on write: SQLite drops tzinfo (keeping wall time),
            # so storing recipient-local times would silently shift the instant.
            job.next_attempt_at = next_window_start(now, tz).astimezone(timezone.utc)
            job.defer_count += 1
            db.commit()
            stats["processed"] += 1
            stats["deferred"] += 1
            continue

        adapter = adapters.get(job.channel.value)
        if adapter is None:
            job.status = JobStatus.dead_letter
            job.last_error = f"no adapter configured for channel {job.channel.value!r}"
            job.dead_at = now
            db.commit()
            stats["processed"] += 1
            stats["dead_letter"] += 1
            continue

        # Atomic claim + write-ahead intent: attempts/intent are committed BEFORE
        # send, so a crash here leaves a sending job for recover_stuck(), never a
        # silent duplicate or a lost send.
        intent_at = now
        claimed = (
            db.query(FollowUpJob)
            .filter(FollowUpJob.id == job.id, FollowUpJob.status == JobStatus.pending)
            .update(
                {"status": JobStatus.sending, "attempts": FollowUpJob.attempts + 1, "intent_at": intent_at},
                synchronize_session=False,
            )
        )
        db.commit()
        if claimed != 1:
            continue
        stats["processed"] += 1
        db.refresh(job)

        try:
            adapter.send(job)
        except DeliveryError as e:
            job.last_error = f"{type(e).__name__}: {e}"[:2000]
            if e.outcome_unknown:
                job.status = JobStatus.needs_review
                stats["needs_review"] += 1
            elif e.retryable and job.attempts < job.max_attempts:
                job.status = JobStatus.pending
                delay = backoff_seconds(job.attempts, retry_base_seconds, jitter_fn)
                job.next_attempt_at = now + timedelta(seconds=delay)
                stats["retried"] += 1
            else:
                job.status = JobStatus.dead_letter
                job.dead_at = now
                stats["dead_letter"] += 1
            db.commit()
            continue
        # Any other exception propagates: the job stays in `sending` with intent
        # recorded, ready for recover_stuck(). That is the crash semantics.

        job.status = JobStatus.sent
        job.sent_at = now
        job.last_error = None
        db.commit()
        stats["sent"] += 1
    return stats


def resolve_job(db: Session, job: FollowUpJob, outcome: str) -> FollowUpJob:
    """Human resolution of a needs_review job. 'unsent' re-queues it and refunds
    the unknown attempt; 'sent' just closes it out."""
    if job.status != JobStatus.needs_review:
        raise ValueError("only needs_review jobs can be resolved")
    if outcome == "sent":
        job.status = JobStatus.sent
        job.sent_at = utcnow()
    elif outcome == "unsent":
        job.status = JobStatus.pending
        job.attempts = max(0, job.attempts - 1)
        job.intent_at = None
        job.next_attempt_at = utcnow()
    else:
        raise ValueError(f"unknown outcome: {outcome!r}")
    db.commit()
    db.refresh(job)
    return job


def worker_loop(stop_event: threading.Event, session_factory, adapters: dict, settings) -> None:
    # Lazy import: app.webhooks imports helpers from this module (acyclic via lazy here).
    from app.webhooks import HttpWebhookSender, process_due_deliveries

    webhook_sender = HttpWebhookSender()
    while not stop_event.is_set():
        try:
            with session_factory() as db:
                process_due_jobs(
                    db, adapters,
                    batch_size=settings.jobs_batch_size,
                    retry_base_seconds=settings.retry_base_seconds,
                    visibility_seconds=settings.jobs_visibility_seconds,
                )
                process_due_deliveries(
                    db, webhook_sender,
                    batch_size=settings.jobs_batch_size,
                    retry_base_seconds=settings.retry_base_seconds,
                    visibility_seconds=settings.jobs_visibility_seconds,
                )
        except Exception as e:  # keep the worker alive; job stays sending for recovery
            print(f"[jobs] worker iteration failed: {e!r}", file=sys.stderr)
        stop_event.wait(settings.jobs_poll_seconds)
