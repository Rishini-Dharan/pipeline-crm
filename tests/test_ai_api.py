from tests.conftest import auth_headers, register


def _setup(client):
    data = register(client)
    return data, auth_headers(data, data["tenant"]["id"])


def _rich_contact(client, headers):
    contact = client.post("/contacts", headers=headers, json={
        "name": "Rich Lead", "email": "rich@acme.com", "phone": "+91-99999",
        "company": "Acme", "notes": "Budget approved, urgent, ready to buy",
    }).json()
    client.post("/deals", headers=headers, json={
        "title": "Won deal", "contact_id": contact["id"], "stage": "won", "value_cents": 600_000,
    })
    return contact


def test_score_hot_lead_creates_followup_job(client):
    _, headers = _setup(client)
    contact = _rich_contact(client, headers)

    r = client.post("/lead-scores", headers=headers, json={"contact_id": contact["id"]})
    assert r.status_code == 201, r.text
    scored = r.json()
    assert scored["band"] == "hot"
    assert scored["score"] == 100
    assert scored["scorer"] == "rules_v1"

    jobs = client.get("/follow-ups", headers=headers).json()
    assert jobs["total"] == 1
    assert jobs["items"][0]["template_key"] == "hot_lead_follow_up"

    latest = client.get(f"/lead-scores/latest?contact_id={contact['id']}", headers=headers)
    assert latest.status_code == 200, latest.text
    assert latest.json()["id"] == scored["id"]


def test_score_minimal_contact_and_latest_404_before_scoring(client):
    _, headers = _setup(client)
    contact = client.post("/contacts", headers=headers, json={"name": "Min", "email": "min@gmail.com"}).json()

    missing = client.get(f"/lead-scores/latest?contact_id={contact['id']}", headers=headers)
    assert missing.status_code == 404

    r = client.post("/lead-scores", headers=headers, json={"contact_id": contact["id"]})
    assert r.status_code == 201, r.text
    assert r.json()["band"] == "cold"
    assert r.json()["score"] == 10
    # Cold lead: no follow-up job.
    assert client.get("/follow-ups", headers=headers).json()["total"] == 0


def test_lead_score_review_flow(client):
    _, headers = _setup(client)
    # Boundary-ish lead: corporate email + company + phone + intent + a deal = 70 (hot, needs review)
    contact = client.post("/contacts", headers=headers, json={
        "name": "Edge", "email": "edge@acme.com", "phone": "123", "company": "Acme", "notes": "interested",
    }).json()
    client.post("/deals", headers=headers, json={"title": "D", "contact_id": contact["id"]})
    scored = client.post("/lead-scores", headers=headers, json={"contact_id": contact["id"]}).json()
    assert scored["needs_review"] is True

    reviewed = client.post(f"/lead-scores/{scored['id']}/review", headers=headers)
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["needs_review"] is False
    assert reviewed.json()["reviewed_by"] is not None

    again = client.post(f"/lead-scores/{scored['id']}/review", headers=headers)
    assert again.status_code == 409


def test_inbox_sales_message_creates_followup(client):
    _, headers = _setup(client)
    r = client.post("/inbox/messages", headers=headers, json={
        "subject": "Pricing and demo quote",
        "body": "Interested in your plans, please send pricing for a trial.",
        "from_address": "buyer@acme.com",
    })
    assert r.status_code == 201, r.text
    msg = r.json()
    assert msg["category"] == "sales_inquiry"
    assert msg["needs_review"] is False
    assert msg["status"] == "auto_sorted"

    jobs = client.get("/follow-ups", headers=headers).json()
    assert jobs["total"] == 1
    assert jobs["items"][0]["template_key"] == "sales_inquiry_follow_up"
    assert jobs["items"][0]["recipient"] == "buyer@acme.com"


def test_inbox_ambiguous_needs_review_then_human_reclassifies(client):
    _, headers = _setup(client)
    msg = client.post("/inbox/messages", headers=headers, json={
        "subject": "Hello", "body": "Just saying hello, no worries.",
    }).json()
    assert msg["category"] == "other"
    assert msg["needs_review"] is True
    assert msg["status"] == "needs_review"
    assert client.get("/follow-ups", headers=headers).json()["total"] == 0

    reviewed = client.post(
        f"/inbox/messages/{msg['id']}/review", headers=headers,
        json={"category_override": "support"},
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["final_category"] == "support"
    assert reviewed.json()["status"] == "reviewed"
    assert reviewed.json()["needs_review"] is False

    again = client.post(f"/inbox/messages/{msg['id']}/review", headers=headers, json={})
    assert again.status_code == 409


def test_inbox_review_bad_category(client):
    _, headers = _setup(client)
    msg = client.post("/inbox/messages", headers=headers, json={"body": "hello there"}).json()
    r = client.post(f"/inbox/messages/{msg['id']}/review", headers=headers, json={"category_override": "nonsense"})
    assert r.status_code == 422


def test_ai_tenancy_and_auth(client):
    _, headers = _setup(client)
    contact = _rich_contact(client, headers)
    scored = client.post("/lead-scores", headers=headers, json={"contact_id": contact["id"]}).json()
    msg = client.post("/inbox/messages", headers=headers, json={"body": "hello there"}).json()

    other = register(client, email="b@example.com", tenant_name="Tenant B")
    hb = auth_headers(other, other["tenant"]["id"])
    assert client.get(f"/lead-scores/latest?contact_id={contact['id']}", headers=hb).status_code == 404
    assert client.get(f"/lead-scores/{scored['id']}", headers=hb).status_code == 404
    assert client.get(f"/inbox/messages/{msg['id']}", headers=hb).status_code == 404
    r = client.post("/inbox/messages", headers=hb, json={"body": "hi", "contact_id": contact["id"]})
    assert r.status_code == 422

    assert client.get("/lead-scores").status_code == 401
    assert client.post("/inbox/messages", json={"body": "hi"}).status_code == 401
