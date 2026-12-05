from app.jobs.adapters import DeliveryError
from app.webhooks import get_webhook_sender
from tests.conftest import auth_headers, register

MON_NOW = {"now": "2026-12-07T10:00:00Z"}


class FakeSender:
    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    def send(self, delivery, endpoint):
        self.calls.append(delivery.id)
        outcome = self.outcomes.pop(0) if self.outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _setup(client, fake=None):
    data = register(client)
    headers = auth_headers(data, data["tenant"]["id"])
    if fake is not None:
        client.app.dependency_overrides[get_webhook_sender] = lambda: fake
    return data, headers


def _endpoint(client, headers, **overrides):
    body = {"url": "https://example.com/hook", "events": ["deal.created"]}
    body.update(overrides)
    return client.post("/webhooks/endpoints", headers=headers, json=body)


def _deliveries(client, headers):
    return client.get("/webhooks/deliveries", headers=headers).json()


def test_create_endpoint_returns_secret_once(client):
    _, headers = _setup(client)
    r = _endpoint(client, headers)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["secret"] and len(created["secret"]) > 20
    assert created["secret_hint"].endswith(created["secret"][-4:])

    listed = client.get("/webhooks/endpoints", headers=headers).json()["items"]
    assert len(listed) == 1
    assert "secret" not in listed[0]  # never returned again
    assert listed[0]["secret_hint"] == created["secret_hint"]

    got = client.get(f"/webhooks/endpoints/{created['id']}", headers=headers)
    assert "secret" not in got.json()


def test_endpoint_validation(client):
    _, headers = _setup(client)
    assert _endpoint(client, headers, url="ftp://example.com/hook").status_code == 422
    assert _endpoint(client, headers, events=["deal.exploded"]).status_code == 422
    assert _endpoint(client, headers, events=[]).status_code == 422


def test_deal_created_emits_and_run_due_delivers(client):
    fake = FakeSender([200])
    _, headers = _setup(client, fake)
    _endpoint(client, headers)

    deal = client.post("/deals", headers=headers, json={"title": "Big Deal"}).json()
    deliveries = _deliveries(client, headers)
    assert deliveries["total"] == 1
    delivery = deliveries["items"][0]
    assert delivery["event_type"] == "deal.created"
    assert delivery["status"] == "queued"
    assert delivery["payload"]["data"]["title"] == "Big Deal"
    assert delivery["payload"]["data"]["id"] == deal["id"]

    r = client.post("/webhooks/deliveries/run-due", headers=headers, json=MON_NOW)
    assert r.status_code == 200, r.text
    assert r.json()["delivered"] == 1

    got = client.get(f"/webhooks/deliveries/{delivery['id']}", headers=headers).json()
    assert got["status"] == "delivered"
    assert got["response_code"] == 200
    assert fake.calls == [delivery["id"]]


def test_subscription_filtering_and_wildcard(client):
    _, headers = _setup(client)
    _endpoint(client, headers, events=["contact.created"], url="https://a.example.com/hook")
    _endpoint(client, headers, events=["*"], url="https://b.example.com/hook")

    client.post("/deals", headers=headers, json={"title": "D"})
    assert _deliveries(client, headers)["total"] == 1  # wildcard only

    client.post("/contacts", headers=headers, json={"name": "Priya"})
    assert _deliveries(client, headers)["total"] == 3  # both endpoints


def test_stage_changed_event_carries_previous_stage(client):
    _, headers = _setup(client)
    _endpoint(client, headers, events=["deal.stage_changed"])
    deal = client.post("/deals", headers=headers, json={"title": "D"}).json()
    assert _deliveries(client, headers)["total"] == 0

    client.patch(f"/deals/{deal['id']}", headers=headers, json={"stage": "qualified", "version": 1})
    deliveries = _deliveries(client, headers)
    assert deliveries["total"] == 1
    data = deliveries["items"][0]["payload"]["data"]
    assert data["previous_stage"] == "lead"
    assert data["stage"] == "qualified"


def test_needs_review_replay_flow(client):
    fake = FakeSender([DeliveryError("HTTP 500", outcome_unknown=True, response_code=500)])
    _, headers = _setup(client, fake)
    _endpoint(client, headers)
    client.post("/deals", headers=headers, json={"title": "D"})
    delivery = _deliveries(client, headers)["items"][0]

    r = client.post("/webhooks/deliveries/run-due", headers=headers, json=MON_NOW)
    assert r.json()["needs_review"] == 1

    replayed = client.post(f"/webhooks/deliveries/{delivery['id']}/replay", headers=headers)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["status"] == "queued"
    assert replayed.json()["attempts"] == 0

    r = client.post("/webhooks/deliveries/run-due", headers=headers, json=MON_NOW)
    assert r.json()["delivered"] == 1  # fake now returns default 200

    conflict = client.post(f"/webhooks/deliveries/{delivery['id']}/replay", headers=headers)
    assert conflict.status_code == 409  # delivered cannot be replayed


def test_tenancy_and_auth(client):
    _, headers = _setup(client)
    endpoint = _endpoint(client, headers).json()
    client.post("/deals", headers=headers, json={"title": "D"})
    delivery = _deliveries(client, headers)["items"][0]

    other = register(client, email="b@example.com", tenant_name="Tenant B")
    hb = auth_headers(other, other["tenant"]["id"])
    assert client.get("/webhooks/endpoints", headers=hb).json()["total"] == 0
    assert client.get(f"/webhooks/endpoints/{endpoint['id']}", headers=hb).status_code == 404
    assert client.get(f"/webhooks/deliveries/{delivery['id']}", headers=hb).status_code == 404
    assert client.post(f"/webhooks/deliveries/{delivery['id']}/replay", headers=hb).status_code == 404

    assert client.get("/webhooks/endpoints").status_code == 401
    assert client.post("/webhooks/deliveries/run-due", json={}).status_code == 401
