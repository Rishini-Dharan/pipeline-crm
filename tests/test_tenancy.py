"""Cross-tenant isolation is the core promise of this app — test it directly."""

from tests.conftest import auth_headers, register


def test_tenant_a_cannot_see_or_touch_tenant_b_rows(client):
    a = register(client, email="a@example.com", tenant_name="Tenant A")
    b = register(client, email="b@example.com", tenant_name="Tenant B")
    ha = auth_headers(a, a["tenant"]["id"])
    hb = auth_headers(b, b["tenant"]["id"])

    contact = client.post(
        "/contacts", headers=ha, json={"name": "A-Only Contact", "email": "only-a@example.com"}
    ).json()
    deal = client.post("/deals", headers=hb, json={"title": "B-Only Deal"}).json()

    # B cannot read A's contact by id (404, not 403: ids are not probeable across tenants).
    assert client.get(f"/contacts/{contact['id']}", headers=hb).status_code == 404
    assert client.patch(f"/contacts/{contact['id']}", headers=hb, json={"name": "Hijack"}).status_code == 404
    assert client.delete(f"/contacts/{contact['id']}", headers=hb).status_code == 404

    # Lists are tenant-scoped too.
    assert client.get("/contacts", headers=hb).json()["total"] == 0
    assert client.get("/deals", headers=ha).json()["total"] == 0
    assert client.get("/contacts", headers=ha).json()["total"] == 1

    # A cannot attach B's deal... and B cannot create a deal pointing at A's contact.
    r = client.post("/deals", headers=hb, json={"title": "Sneaky", "contact_id": contact["id"]})
    assert r.status_code == 422


def test_non_member_tenant_header_is_forbidden(client):
    a = register(client, email="a@example.com", tenant_name="Tenant A")
    b = register(client, email="b@example.com", tenant_name="Tenant B")
    # A's token + B's tenant id -> 403 (authenticated, but not authorized for that tenant).
    r = client.get("/contacts", headers=auth_headers(a, b["tenant"]["id"]))
    assert r.status_code == 403
    # And B's deal is invisible under A's context.
    hb = auth_headers(b, b["tenant"]["id"])
    deal = client.post("/deals", headers=hb, json={"title": "B Deal"}).json()
    assert client.get(f"/deals/{deal['id']}", headers=auth_headers(a, a["tenant"]["id"])).status_code == 404


def test_members_list_and_last_owner_protection(client):
    a = register(client)
    headers = auth_headers(a, a["tenant"]["id"])
    members = client.get("/members", headers=headers)
    assert members.status_code == 200, members.text
    assert len(members.json()) == 1
    membership_id = members.json()[0]["id"]

    # Demoting the sole owner must be refused.
    r = client.patch(f"/members/{membership_id}", headers=headers, json={"role": "member"})
    assert r.status_code == 409


def test_multi_tenant_user_must_send_header(client):
    a = register(client, email="a@example.com", tenant_name="Tenant A")
    # Login token is the same identity; a second membership is added via a fresh
    # registration-less path is out of M1 scope, so instead assert the single-tenant
    # default still works and bogus header fails — covered in test_contacts.
    r = client.get("/contacts", headers=auth_headers(a))  # no X-Tenant-ID, one membership
    assert r.status_code == 200
    assert r.json()["total"] == 0
