from app.jobs.adapters import DeliveryError, get_delivery_adapters
from tests.conftest import auth_headers, register

MON_NOW = {"now": "2026-12-07T10:00:00Z"}  # Monday 10:00 UTC (business hours)


class FakeAdapter:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def send(self, job):
        self.calls.append(job.id)
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if isinstance(outcome, Exception):
            raise outcome


def _setup(client, fake=None):
    data = register(client)
    headers = auth_headers(data, data["tenant"]["id"])
    if fake is not None:
        client.app.dependency_overrides[get_delivery_adapters] = lambda: {
            "dry_run": fake, "webhook": fake,
        }
    return data, headers


def _create(client, headers, **overrides):
    body = {
        "channel": "dry_run",
        "template_key": "follow_up_1",
        "recipient": "lead@example.com",
        "payload": {"subject": "Checking in"},
        "scheduled_at": "2026-12-07T09:00:00Z",
        "recipient_timezone": "UTC",
    }
    body.update(overrides)
    return client.post("/follow-ups", headers=headers, json=body)


def test_create_follow_up_defaults(client):
    _, headers = _setup(client)
    r = _create(client, headers)
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["status"] == "pending"
    assert job["attempts"] == 0
    assert job["max_attempts"] == 3
    assert job["channel"] == "dry_run"
    assert job["idempotency_key"] is None


def test_idempotency_key_replay_returns_original_job(client):
    _, headers = _setup(client)
    h = {**headers, "Idempotency-Key": "onboarding-email-42"}
    first = client.post("/follow-ups", headers=h, json={
        "template_key": "welcome", "recipient": "a@example.com",
    })
    assert first.status_code == 201, first.text
    second = client.post("/follow-ups", headers=h, json={
        "template_key": "welcome", "recipient": "a@example.com",
    })
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]

    total = client.get("/follow-ups", headers=headers).json()["total"]
    assert total == 1


def test_run_due_sends_due_job(client):
    fake = FakeAdapter(["ok"])
    _, headers = _setup(client, fake)
    job = _create(client, headers).json()

    r = client.post("/follow-ups/run-due", headers=headers, json=MON_NOW)
    assert r.status_code == 200, r.text
    assert r.json()["sent"] == 1

    got = client.get(f"/follow-ups/{job['id']}", headers=headers).json()
    assert got["status"] == "sent"
    assert got["sent_at"] is not None
    assert fake.calls == [job["id"]]


def test_run_due_ignores_not_yet_due_job(client):
    fake = FakeAdapter(["ok"])
    _, headers = _setup(client, fake)
    _create(client, headers, scheduled_at="2026-12-08T09:00:00Z")

    r = client.post("/follow-ups/run-due", headers=headers, json=MON_NOW)
    assert r.json()["processed"] == 0
    assert fake.calls == []


def test_outcome_unknown_then_resolve(client):
    fake = FakeAdapter([DeliveryError("HTTP 500: outcome unknown", outcome_unknown=True)])
    _, headers = _setup(client, fake)
    job = _create(client, headers).json()

    r = client.post("/follow-ups/run-due", headers=headers, json=MON_NOW)
    assert r.json()["needs_review"] == 1

    resolved = client.post(f"/follow-ups/{job['id']}/resolve", headers=headers, json={"outcome": "sent"})
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "sent"

    # Resolving a non-needs_review job is a conflict.
    again = client.post(f"/follow-ups/{job['id']}/resolve", headers=headers, json={"outcome": "sent"})
    assert again.status_code == 409


def test_tenant_isolation(client):
    a = register(client, email="a@example.com", tenant_name="Tenant A")
    b = register(client, email="b@example.com", tenant_name="Tenant B")
    ha = auth_headers(a, a["tenant"]["id"])
    hb = auth_headers(b, b["tenant"]["id"])
    job = _create(client, ha).json()

    assert client.get("/follow-ups", headers=hb).json()["total"] == 0
    assert client.get(f"/follow-ups/{job['id']}", headers=hb).status_code == 404
    assert client.post(f"/follow-ups/{job['id']}/resolve", headers=hb, json={"outcome": "sent"}).status_code == 404


def test_invalid_timezone_and_cross_tenant_contact_rejected(client):
    _, headers = _setup(client)
    assert _create(client, headers, recipient_timezone="Mars/Olympus").status_code == 422

    other = register(client, email="b@example.com", tenant_name="Tenant B")
    contact = client.post(
        "/contacts", headers=auth_headers(other, other["tenant"]["id"]),
        json={"name": "Theirs", "email": "theirs@example.com"},
    ).json()
    assert _create(client, headers, contact_id=contact["id"]).status_code == 422


def test_follow_up_routes_require_auth(client):
    assert client.get("/follow-ups").status_code == 401
    assert client.post("/follow-ups", json={"template_key": "t", "recipient": "r"}).status_code == 401
    assert client.post("/follow-ups/run-due", json=MON_NOW).status_code == 401
