from tests.conftest import auth_headers, register


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_register_creates_tenant_owner_and_tokens(client):
    data = register(client)
    assert data["user"]["email"] == "a@example.com"
    assert data["tenant"]["name"] == "Acme Agency"
    assert data["access_token"] and data["refresh_token"]

    me = client.get("/auth/me", headers=auth_headers(data))
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["user"]["email"] == "a@example.com"
    assert len(body["memberships"]) == 1
    assert body["memberships"][0]["role"] == "owner"
    assert body["memberships"][0]["tenant_id"] == data["tenant"]["id"]


def test_register_duplicate_email_conflicts(client):
    register(client)
    r = client.post(
        "/auth/register",
        json={"name": "Other", "email": "a@example.com", "password": "supersecret1", "tenant_name": "Two"},
    )
    assert r.status_code == 409


def test_register_short_password_rejected(client):
    r = client.post(
        "/auth/register",
        json={"name": "X", "email": "x@example.com", "password": "short", "tenant_name": "T"},
    )
    assert r.status_code == 422


def test_login_ok_and_wrong_password_same_error(client):
    register(client)
    ok = client.post("/auth/login", json={"email": "a@example.com", "password": "supersecret1"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["tenant"]["name"] == "Acme Agency"

    wrong_pw = client.post("/auth/login", json={"email": "a@example.com", "password": "nope-nope-nope"})
    unknown = client.post("/auth/login", json={"email": "ghost@example.com", "password": "supersecret1"})
    assert wrong_pw.status_code == 401
    assert unknown.status_code == 401
    assert wrong_pw.json()["detail"] == unknown.json()["detail"]  # no account enumeration


def test_refresh_issues_new_pair_and_access_token_cannot_refresh(client):
    data = register(client)
    r = client.post("/auth/refresh", json={"refresh_token": data["refresh_token"]})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["access_token"] != data["access_token"]  # new jti/expiry

    me = client.get("/auth/me", headers=auth_headers(new))
    assert me.status_code == 200

    # An access token is not a refresh token (type confusion guard).
    bad = client.post("/auth/refresh", json={"refresh_token": data["access_token"]})
    assert bad.status_code == 401


def test_refresh_token_cannot_be_used_as_access_token(client):
    data = register(client)
    r = client.get("/auth/me", headers={"Authorization": f"Bearer {data['refresh_token']}"})
    assert r.status_code == 401


def test_me_requires_bearer_token(client):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401
