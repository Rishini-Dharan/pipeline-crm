import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db, install_booking_guards
from app.main import create_app


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    install_booking_guards(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    # Lifespan's init_db() would touch the real (file) DB; tests build their own schema.
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()


def register(client, email="a@example.com", tenant_name="Acme Agency", name="Rishi"):
    r = client.post(
        "/auth/register",
        json={"name": name, "email": email, "password": "supersecret1", "tenant_name": tenant_name},
    )
    assert r.status_code == 201, r.text
    return r.json()


def auth_headers(token_data, tenant_id=None):
    headers = {"Authorization": f"Bearer {token_data['access_token']}"}
    if tenant_id:
        headers["X-Tenant-ID"] = tenant_id
    return headers
