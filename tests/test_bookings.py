from tests.conftest import auth_headers, register


def _setup(client):
    data = register(client)
    headers = auth_headers(data, data["tenant"]["id"])
    return data, headers, data["user"]["id"]


def _create(client, headers, host_id, **overrides):
    body = {
        "title": "Discovery call",
        "host_user_id": host_id,
        "start_at": "2026-12-07T09:00:00Z",  # Monday
        "end_at": "2026-12-07T09:30:00Z",
        "timezone": "UTC",
    }
    body.update(overrides)
    return client.post("/bookings", headers=headers, json=body)


def test_create_booking_and_reminder_job(client):
    _, headers, host = _setup(client)
    r = _create(client, headers, host)
    assert r.status_code == 201, r.text
    booking = r.json()
    assert booking["status"] == "booked"
    assert booking["version"] == 1
    assert booking["reminder_job_id"] is not None

    jobs = client.get("/follow-ups", headers=headers).json()
    assert jobs["total"] == 1
    job = jobs["items"][0]
    assert job["template_key"] == "booking_reminder"
    assert "08:30:00" in job["scheduled_at"]  # 30 min before 09:00 start
    assert job["payload"]["booking_id"] == booking["id"]


def test_remind_before_zero_creates_no_reminder(client):
    _, headers, host = _setup(client)
    r = _create(client, headers, host, remind_before_minutes=0)
    assert r.status_code == 201, r.text
    assert r.json()["reminder_job_id"] is None
    assert client.get("/follow-ups", headers=headers).json()["total"] == 0


def test_overlap_conflicts_but_adjacent_is_ok(client):
    _, headers, host = _setup(client)
    assert _create(client, headers, host).status_code == 201

    overlap = _create(client, headers, host,
                      start_at="2026-12-07T09:15:00Z", end_at="2026-12-07T09:45:00Z")
    assert overlap.status_code == 409, overlap.text

    adjacent = _create(client, headers, host,
                       start_at="2026-12-07T09:30:00Z", end_at="2026-12-07T10:00:00Z")
    assert adjacent.status_code == 201, adjacent.text


def test_cancel_frees_slot_and_deletes_reminder(client):
    _, headers, host = _setup(client)
    booking = _create(client, headers, host).json()

    cancelled = client.post(f"/bookings/{booking['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["version"] == 2
    assert client.get("/follow-ups", headers=headers).json()["total"] == 0

    # Slot is free again, and double-cancel is a conflict.
    assert _create(client, headers, host).status_code == 201
    again = client.post(f"/bookings/{booking['id']}/cancel", headers=headers)
    assert again.status_code == 409


def test_patch_reschedule_syncs_reminder_and_checks_version(client):
    _, headers, host = _setup(client)
    booking = _create(client, headers, host).json()

    moved = client.patch(
        f"/bookings/{booking['id']}", headers=headers,
        json={"start_at": "2026-12-07T11:00:00Z", "end_at": "2026-12-07T11:30:00Z", "version": 1},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["version"] == 2
    assert "11:00:00" in moved.json()["start_at"]

    jobs = client.get("/follow-ups", headers=headers).json()["items"]
    assert len(jobs) == 1
    assert "10:30:00" in jobs[0]["scheduled_at"]  # reminder moved with the booking

    stale = client.patch(
        f"/bookings/{booking['id']}", headers=headers,
        json={"title": "Hijack", "version": 1},
    )
    assert stale.status_code == 409


def test_patch_into_overlap_conflicts(client):
    _, headers, host = _setup(client)
    first = _create(client, headers, host).json()
    _create(client, headers, host, start_at="2026-12-07T13:00:00Z", end_at="2026-12-07T13:30:00Z")

    clash = client.patch(
        f"/bookings/{first['id']}", headers=headers,
        json={"start_at": "2026-12-07T13:15:00Z", "end_at": "2026-12-07T13:45:00Z", "version": 1},
    )
    assert clash.status_code == 409


def test_availability_slots(client):
    _, headers, host = _setup(client)
    _create(client, headers, host)  # Mon 09:00-09:30 UTC

    r = client.get(
        f"/bookings/availability?host_user_id={host}&date=2026-12-07&timezone=UTC",
        headers=headers,
    )
    assert r.status_code == 200, r.text
    slots = r.json()["slots"]
    assert len(slots) == 15  # 16 half-hour slots 09:00-17:00 minus the booked one
    assert "09:30:00" in slots[0]["start_at"]
    assert all("09:00:00" not in s["start_at"] for s in slots)

    sunday = client.get(
        f"/bookings/availability?host_user_id={host}&date=2026-12-06&timezone=UTC",
        headers=headers,
    )
    assert sunday.json()["slots"] == []


def test_validation_and_tenancy(client):
    data, headers, host = _setup(client)
    assert _create(client, headers, host,
                   start_at="2026-12-07T10:00:00Z", end_at="2026-12-07T09:00:00Z").status_code == 422
    assert _create(client, headers, host, timezone="Mars/Olympus").status_code == 422

    other = register(client, email="b@example.com", tenant_name="Tenant B")
    hb = auth_headers(other, other["tenant"]["id"])
    booking = _create(client, headers, host).json()
    assert client.get(f"/bookings/{booking['id']}", headers=hb).status_code == 404
    assert client.get("/bookings", headers=hb).json()["total"] == 0
    # Host must be a member of the creating tenant.
    assert _create(client, hb, host).status_code == 422


def test_booking_routes_require_auth(client):
    assert client.get("/bookings").status_code == 401
    assert client.get("/bookings/availability?host_user_id=x&date=2026-12-07").status_code == 401
