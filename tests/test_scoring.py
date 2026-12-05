import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Band, Contact, Deal, Membership, Role, Stage, Tenant, User
from app.scoring import RuleLeadScorer
from app.security import hash_password
from app.triage import RuleTriageClassifier


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    yield session
    session.close()


def _make(db, contact_kw, deals=()):
    tenant = Tenant(name="Agency")
    user = User(name="Owner", email="o@example.com", password_hash=hash_password("supersecret1"))
    db.add_all([tenant, user])
    db.flush()
    db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.owner))
    db.flush()
    contact = Contact(tenant_id=tenant.id, created_by=user.id, **contact_kw)
    db.add(contact)
    db.flush()
    for stage, value in deals:
        db.add(Deal(
            tenant_id=tenant.id, contact_id=contact.id, created_by=user.id,
            title="D", stage=stage, value_cents=value,
        ))
    db.commit()
    db.refresh(contact)
    return contact


def test_rich_contact_scores_hot_capped(db):
    contact = _make(db, dict(
        name="Rich", email="rich@acme.com", phone="+91-99999", company="Acme",
        notes="Budget approved, urgent, ready to buy",
    ), deals=[(Stage.won, 600_000)])
    result = RuleLeadScorer().score(db, contact)
    # 10+15+10+15+15+10+10+10+15+10 = 120 -> capped at 100
    assert result.score == 100
    assert result.band == Band.hot
    assert result.needs_review is False
    assert any("budget" in r for r in result.reasons)
    assert any("won deal" in r for r in result.reasons)
    assert result.signals["corporate_email"] is True


def test_minimal_free_email_contact_is_cold(db):
    contact = _make(db, dict(name="Min", email="min@gmail.com"))
    result = RuleLeadScorer().score(db, contact)
    assert result.score == 10  # email only; free domain earns no corporate points
    assert result.band == Band.cold
    assert result.needs_review is False
    assert result.signals["corporate_email"] is False


def test_boundary_score_needs_review(db):
    # corporate email 25 + company 15 + phone 10 + intent 10 + has-deal 10 = 70 (hot boundary)
    contact = _make(
        db,
        dict(name="Edge", email="edge@acme.com", phone="123", company="Acme", notes="interested"),
        deals=[(Stage.lead, 0)],
    )
    result = RuleLeadScorer().score(db, contact)
    assert result.score == 70
    assert result.band == Band.hot
    assert result.needs_review is True


def test_no_signals_scores_zero(db):
    contact = _make(db, dict(name="Nobody"))
    result = RuleLeadScorer().score(db, contact)
    assert result.score == 0
    assert result.band == Band.cold
    assert result.reasons == []


# --- triage units -------------------------------------------------------------

def test_triage_sales_strong():
    r = RuleTriageClassifier().classify(
        "Pricing and demo quote", "Interested in your plans, please send pricing for a trial."
    )
    assert r.category == "sales_inquiry"
    assert r.confidence >= 0.6
    assert r.needs_review is False
    assert any("pricing" in reason for reason in r.reasons)


def test_triage_billing():
    r = RuleTriageClassifier().classify(
        "Invoice payment failed", "My payment was charged twice, I need a refund for this invoice."
    )
    assert r.category == "billing"
    assert r.needs_review is False


def test_triage_support():
    r = RuleTriageClassifier().classify(
        "App error: crash on login", "The app is broken and not working, please help, this is a problem."
    )
    assert r.category == "support"
    assert r.needs_review is False


def test_triage_spam_caps_and_links():
    r = RuleTriageClassifier().classify(
        None, "FREE MONEY WINNER click here http://a.example http://b.example www.c.example limited offer"
    )
    assert r.category == "spam"
    assert r.confidence >= 0.6


def test_triage_ambiguous_needs_review():
    r = RuleTriageClassifier().classify("Hello there", "Just saying hello.")
    assert r.category == "other"
    assert r.confidence == 0.25
    assert r.needs_review is True


def test_triage_tie_is_low_confidence():
    # "price" (sales +1) vs "help" (support +1): tie -> confidence 1/(1+1+1) < threshold.
    r = RuleTriageClassifier().classify(None, "price help")
    assert r.confidence < 0.6
    assert r.needs_review is True
