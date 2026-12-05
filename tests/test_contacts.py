from tests.conftest import auth_headers, register


def _setup(client):
    data = register(client)
    return data, auth_headers(data, data["tenant"]["id"])


def test_create_and_get_contact(client):
    data, headers = _setup(client)
    r = client.post(
        "/contacts",
        headers=headers,
        json={"name": "Priya", "email": "Priya@Example.com", "company": "Studio North"},
    )
    assert r.status_code == 201, r.text
    contact = r.json()
    assert contact["email"] == "priya@example.com"  # normalized
    assert contact["tenant_id"] == data["tenant"]["id"]

    got = client.get(f"/contacts/{contact['id']}", headers=headers)
    assert got.status_code == 200
    assert got.json()["name"] == "Priya"


def test_duplicate_email_same_tenant_conflicts_but_other_tenant_ok(client):
    data, headers = _setup(client)
    client.post("/contacts", headers=headers, json={"name": "Priya", "email": "priya@example.com"})
    dup = client.post("/contacts", headers=headers, json={"name": "P2", "email": "priya@example.com"})
    assert dup.status_code == 409

    other = register(client, email="b@example.com", tenant_name="Beta")
    r = client.post(
        "/contacts",
        headers=auth_headers(other, other["tenant"]["id"]),
        json={"name": "Priya", "email": "priya@example.com"},
    )
    assert r.status_code == 201, r.text


def test_contacts_without_email_do_not_collide(client):
    _, headers = _setup(client)
    for _ in range(2):
        r = client.post("/contacts", headers=headers, json={"name": "No Email"})
        assert r.status_code == 201, r.text


def test_search_and_pagination(client):
    _, headers = _setup(client)
    for i in range(5):
        client.post("/contacts", headers=headers, json={"name": f"Acme User {i}", "company": "Acme"})
    client.post("/contacts", headers=headers, json={"name": "Zed", "company": "Other"})

    page = client.get("/contacts?search=acme&limit=2&offset=0", headers=headers).json()
    assert page["total"] == 5
    assert len(page["items"]) == 2
    page2 = client.get("/contacts?search=acme&limit=2&offset=4", headers=headers).json()
    assert len(page2["items"]) == 1
    ids = {c["id"] for c in page["items"]} | {c["id"] for c in page2["items"]}
    assert len(ids) == 3  # no overlap across pages (stable ordering)


def test_update_and_delete_contact(client):
    _, headers = _setup(client)
    created = client.post("/contacts", headers=headers, json={"name": "Old"}).json()
    r = client.patch(f"/contacts/{created['id']}", headers=headers, json={"name": "New", "company": "Co"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "New"

    assert client.delete(f"/contacts/{created['id']}", headers=headers).status_code == 204
    assert client.get(f"/contacts/{created['id']}", headers=headers).status_code == 404


def test_contact_routes_require_auth_and_tenant(client):
    data, headers = _setup(client)
    assert client.get("/contacts").status_code == 401
    # User has exactly one tenant, so omitting X-Tenant-ID works; a bogus one does not.
    assert client.get("/contacts", headers=auth_headers(data)).status_code == 200
    bogus = client.get("/contacts", headers=auth_headers(data, "no-such-tenant"))
    assert bogus.status_code == 403
