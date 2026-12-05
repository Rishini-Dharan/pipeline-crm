"""The DB-level guard must reject overlaps even when the app pre-check is bypassed
(direct ORM inserts) — that is the whole point of a database constraint."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, install_booking_guards
from app.models import Booking, BookingStatus, Membership, Role, Tenant, User
from app.security import hash_password

START = datetime(2026, 12, 7, 9, 0)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    install_booking_guards(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    session = factory()
    yield session
    session.close()


def _tenant_with_hosts(db, *emails):
    tenant = Tenant(name="Agency")
    db.add(tenant)
    db.flush()
    hosts = []
    for email in emails:
        user = User(name=email, email=email, password_hash=hash_password("supersecret1"))
        db.add(user)
        db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.owner))
        hosts.append(user)
    db.commit()
    return tenant, hosts


def _booking(db, tenant, host, start=START, minutes=30, status=BookingStatus.booked):
    booking = Booking(
        tenant_id=tenant.id,
        host_user_id=host.id,
        created_by=host.id,
        title="Direct",
        start_at=start,
        end_at=start + timedelta(minutes=minutes),
        timezone="UTC",
        status=status,
    )
    db.add(booking)
    db.commit()
    return booking


def test_db_guard_rejects_overlap_bypassing_app(db):
    tenant, (host,) = _tenant_with_hosts(db, "h@example.com")
    _booking(db, tenant, host)
    with pytest.raises(IntegrityError):
        _booking(db, tenant, host, start=START + timedelta(minutes=15))
    db.rollback()


def test_db_guard_allows_adjacent_other_host_and_after_cancel(db):
    tenant, (host, other_host) = _tenant_with_hosts(db, "h@example.com", "o@example.com")
    first = _booking(db, tenant, host)

    # Adjacent (half-open [start, end)) is fine.
    _booking(db, tenant, host, start=START + timedelta(minutes=30))
    # Same time, different host is fine.
    _booking(db, tenant, other_host)

    # Cancelled bookings no longer block the slot.
    first.status = BookingStatus.cancelled
    db.commit()
    _booking(db, tenant, host)  # would have clashed with `first` only
