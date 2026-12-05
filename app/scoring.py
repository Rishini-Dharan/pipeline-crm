"""Explainable lead scoring (M5).

Rules first: every point is itemised in `reasons` and the raw `signals` dict is
stored on the LeadScore row, so a score can always be defended line-by-line in
an interview. The LeadScorer protocol is the swap point for an LLM-backed
scorer later — same ScoreResult shape, no call-site changes.
"""

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from app.models import Band, Contact, Deal, Stage

HOT_MIN = 70
WARM_MIN = 40
FREE_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com",
    "proton.me", "protonmail.com", "aol.com", "gmx.com",
}
BUDGET_WORDS = ("budget",)
URGENCY_WORDS = ("urgent", "asap", "deadline", "next month", "next quarter", "this week")
INTENT_WORDS = ("interested", "ready to buy", "decision maker", "sign up", "purchase")


@dataclass
class ScoreResult:
    score: int
    band: Band
    needs_review: bool
    reasons: list[str]
    signals: dict


class LeadScorer(Protocol):
    name: str

    def score(self, db: Session, contact: Contact) -> ScoreResult: ...


class RuleLeadScorer:
    name = "rules_v1"

    def score(self, db: Session, contact: Contact) -> ScoreResult:
        deals = (
            db.query(Deal)
            .filter(Deal.contact_id == contact.id, Deal.tenant_id == contact.tenant_id)
            .all()
        )
        notes = (contact.notes or "").lower()
        domain = contact.email.rsplit("@", 1)[-1].lower() if contact.email and "@" in contact.email else None

        signals = {
            "email_present": bool(contact.email),
            "corporate_email": bool(domain) and domain not in FREE_EMAIL_DOMAINS,
            "phone_present": bool(contact.phone),
            "company_present": bool(contact.company),
            "budget_mentioned": any(w in notes for w in BUDGET_WORDS),
            "urgency_mentioned": any(w in notes for w in URGENCY_WORDS),
            "intent_mentioned": any(w in notes for w in INTENT_WORDS),
            "deal_count": len(deals),
            "has_won_deal": any(d.stage == Stage.won for d in deals),
            "max_deal_value_cents": max((d.value_cents for d in deals), default=0),
        }

        rubric = [
            ("email present", 10, signals["email_present"]),
            ("corporate email domain", 15, signals["corporate_email"]),
            ("phone present", 10, signals["phone_present"]),
            ("company present", 15, signals["company_present"]),
            ("budget mentioned in notes", 15, signals["budget_mentioned"]),
            ("urgency mentioned in notes", 10, signals["urgency_mentioned"]),
            ("buying intent mentioned in notes", 10, signals["intent_mentioned"]),
            ("has a deal", 10, signals["deal_count"] > 0),
            ("has a won deal", 15, signals["has_won_deal"]),
            ("deal value >= 500000 cents", 10, signals["max_deal_value_cents"] >= 500_000),
        ]
        reasons: list[str] = []
        total = 0
        for label, points, hit in rubric:
            if hit:
                total += points
                reasons.append(f"{label} (+{points})")
        score = min(total, 100)

        if score >= HOT_MIN:
            band = Band.hot
        elif score >= WARM_MIN:
            band = Band.warm
        else:
            band = Band.cold
        # Within 5 points of a band boundary: treat the band as provisional.
        needs_review = (HOT_MIN - 5 <= score < HOT_MIN + 5) or (WARM_MIN - 5 <= score < WARM_MIN + 5)
        return ScoreResult(score=score, band=band, needs_review=needs_review, reasons=reasons, signals=signals)


def get_lead_scorer() -> LeadScorer:
    """DI provider. Swap RuleLeadScorer for an LLM-backed implementation here."""
    return RuleLeadScorer()
