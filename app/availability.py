"""Free-slot computation over the Mon-Fri 09:00-17:00 business window."""

from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.jobs.engine import BUSINESS_END, BUSINESS_START, aware
from app.models import Booking, BookingStatus


def free_slots(
    db: Session,
    host_user_id: str,
    day: date,
    tz,
    *,
    slot_minutes: int = 30,
    duration_minutes: int = 30,
) -> list[tuple[datetime, datetime]]:
    """Half-open [start, end) slots on `day` (in tz) that don't overlap a booking."""
    if day.weekday() >= 5:
        return []
    window_start_local = datetime.combine(day, BUSINESS_START).replace(tzinfo=tz)
    window_end_local = datetime.combine(day, BUSINESS_END).replace(tzinfo=tz)
    window_start = window_start_local.astimezone(timezone.utc)
    window_end = window_end_local.astimezone(timezone.utc)

    booked = (
        db.query(Booking)
        .filter(
            Booking.host_user_id == host_user_id,
            Booking.status == BookingStatus.booked,
        )
        .all()
    )
    # Datetime comparisons go through aware() in Python: SQLite stores naive UTC
    # wall times, so SQL-side aware bindings would compare inconsistently.
    taken = [
        (aware(b.start_at), aware(b.end_at))
        for b in booked
        if aware(b.start_at) < window_end and aware(b.end_at) > window_start
    ]

    slots: list[tuple[datetime, datetime]] = []
    cursor = window_start
    step = timedelta(minutes=slot_minutes)
    length = timedelta(minutes=duration_minutes)
    while cursor + length <= window_end:
        slot_end = cursor + length
        if not any(cursor < b_end and slot_end > b_start for b_start, b_end in taken):
            slots.append((cursor, slot_end))
        cursor += step
    return slots
