from tests.conftest import auth_headers, register


def _setup(client):
    data = register(client)
    return data, auth_headers(data, data["tenant"]["id"])


def _make_deal(client, headers, **overrides):
    body = {"title": "Website redesign", "value_cents": 150000}
    body.update(overrides)
    r = client.post("/deals", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_create_deal_defaults_lead_and_version_1(client):
    _, headers = _setup(client)
    deal = _make_deal(client, headers)
    assert deal["stage"] == "lead"
    assert deal["version"] == 1
    assert deal["value_cents"] == 150000


def test_update_with_correct_version_bumps_it(client):
    _, headers = _setup(client)
    deal = _make_deal(client, headers)
    r = client.patch(
        f"/deals/{deal['id']}", headers=headers,
        json={"stage": "proposal", "version": 1},
    )
    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "proposal"
    assert r.json()["version"] == 2


def test_stale_version_conflicts_instead_of_lost_update(client):
    _, headers = _setup(client)
    deal = _make_deal(client, headers)
    client.patch(f"/deals/{deal['id']}", headers=headers, json={"stage": "qualified", "version": 1})
    stale = client.patch(
        f"/deals/{deal['id']}", headers=headers,
        json={"stage": "lost", "version": 1},  # stale: current is 2
    )
    assert stale.status_code == 409


def test_update_requires_version_field(client):
    _, headers = _setup(client)
    deal = _make_deal(client, headers)
    r = client.patch(f"/deals/{deal['id']}", headers=headers, json={"stage": "won"})
    assert r.status_code == 422


def test_stage_and_contact_filters(client):
    _, headers = _setup(client)
    contact = client.post("/contacts", headers=headers, json={"name": "Priya"}).json()
    _make_deal(client, headers, stage="lead", contact_id=contact["id"])
    _make_deal(client, headers, stage="won")

    leads = client.get("/deals?stage=lead", headers=headers).json()
    assert leads["total"] == 1

    by_contact = client.get(f"/deals?contact_id={contact['id']}", headers=headers).json()
    assert by_contact["total"] == 1
    assert by_contact["items"][0]["stage"] == "lead"


def test_deal_contact_must_exist_in_same_tenant(client):
    _, headers = _setup(client)
    r = client.post("/deals", headers=headers, json={"title": "X", "contact_id": "nope"})
    assert r.status_code == 422


def test_delete_deal(client):
    _, headers = _setup(client)
    deal = _make_deal(client, headers)
    assert client.delete(f"/deals/{deal['id']}", headers=headers).status_code == 204
    assert client.get(f"/deals/{deal['id']}", headers=headers).status_code == 404
