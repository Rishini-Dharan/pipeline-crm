"""Explainable inbox triage (M5).

Weighted keyword rules per category; confidence = top / (top + runner-up + 1),
so a single weak or contested signal lands below REVIEW_THRESHOLD and goes to a
human instead of being auto-sorted confidently-wrong. Every matched keyword is
kept in `reasons`. The TriageClassifier protocol is the swap point for an
LLM-backed classifier later — same TriageResult shape.
"""

import re
from dataclasses import dataclass
from typing import Protocol

CATEGORIES = ("sales_inquiry", "support", "billing", "spam", "other")
REVIEW_THRESHOLD = 0.60
# Deterministic tie-break when two categories score equally.
PRIORITY = ("billing", "support", "sales_inquiry", "spam")

KEYWORD_WEIGHTS: dict[str, dict[str, int]] = {
    "sales_inquiry": {
        "pricing": 2, "price": 1, "quote": 2, "demo": 2, "buy": 1,
        "purchase": 1, "trial": 1, "interested": 1, "plans": 1, "cost": 1, "sales": 1,
    },
    "support": {
        "help": 1, "problem": 2, "error": 2, "bug": 2, "broken": 2,
        "issue": 1, "support": 1, "can't": 1, "cannot": 1, "not working": 2, "crash": 2,
    },
    "billing": {
        "invoice": 2, "payment": 2, "refund": 2, "billing": 2,
        "charge": 1, "charged": 1, "bill": 1, "subscription": 1,
    },
    "spam": {
        "free money": 3, "lottery": 3, "winner": 2, "click here": 2,
        "limited offer": 2, "giveaway": 2, "crypto": 1, "unsubscribe": 1,
    },
}


@dataclass
class TriageResult:
    category: str
    confidence: float
    reasons: list[str]
    needs_review: bool


class TriageClassifier(Protocol):
    def classify(self, subject: str | None, body: str) -> TriageResult: ...


def _matched(text: str, keywords: dict[str, int]) -> list[tuple[str, int]]:
    hits = []
    for kw, weight in keywords.items():
        if re.search(r"\b" + re.escape(kw) + r"\b", text):
            hits.append((kw, weight))
    return hits


class RuleTriageClassifier:
    def classify(self, subject: str | None, body: str) -> TriageResult:
        text = f"{subject or ''}\n{body or ''}".lower()
        scores: dict[str, int] = {}
        hits_by_cat: dict[str, list[tuple[str, int]]] = {}
        for category, keywords in KEYWORD_WEIGHTS.items():
            hits = _matched(text, keywords)
            hits_by_cat[category] = hits
            scores[category] = sum(w for _, w in hits)

        # Structural spam signals (explainable, cheap).
        boost_reasons: list[str] = []
        link_count = text.count("http") + text.count("www.")
        if link_count >= 3:
            scores["spam"] += 2
            boost_reasons.append(f"{link_count} links (+2)")
        if (body or "").count("!") >= 4:
            scores["spam"] += 1
            boost_reasons.append("4+ exclamation marks (+1)")
        alpha = [c for c in (subject or "") + (body or "") if c.isalpha()]
        upper = [c for c in (subject or "") + (body or "") if c.isupper()]
        if len(alpha) > 20 and upper and len(upper) / len(alpha) > 0.6:
            scores["spam"] += 2
            boost_reasons.append("mostly uppercase (+2)")

        ranked = sorted(scores.values(), reverse=True)
        top_score = ranked[0] if ranked else 0
        second_score = ranked[1] if len(ranked) > 1 else 0
        if top_score == 0:
            return TriageResult(category="other", confidence=0.25,
                                reasons=["no category signals matched"], needs_review=True)

        category = next(c for c in PRIORITY if scores[c] == top_score)
        confidence = round(min(0.99, top_score / (top_score + second_score + 1)), 3)
        reasons = [
            f"{kw} (+{w})"
            for kw, w in sorted(hits_by_cat[category], key=lambda kv: (-kv[1], kv[0]))
        ]
        if category == "spam":
            reasons += boost_reasons
        return TriageResult(
            category=category,
            confidence=confidence,
            reasons=reasons,
            needs_review=confidence < REVIEW_THRESHOLD,
        )


def get_triage_classifier() -> TriageClassifier:
    """DI provider. Swap RuleTriageClassifier for an LLM-backed one here."""
    return RuleTriageClassifier()
