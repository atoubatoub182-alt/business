"""Event taxonomy + confirmed-vs-rumor classification.

Category: what happened (earnings/ma/regulatory/…).
Class: how well it is sourced — CONFIRMED (official), RUMOR
(hedged sourcing), SPECULATIVE (opinion), UNVERIFIED (default).
"""

from __future__ import annotations

import re
from typing import Any

from .types import EventCategory, EventClass

#: (category, patterns) — first match with enough hits wins
_CATEGORY_RULES: tuple[tuple[EventCategory, tuple[str, ...]], ...] = (
    (EventCategory.EARNINGS, (
        r"\bearnings\b", r"\bquarterly results\b", r"\bq[1-4] results\b",
        r"\bnet income\b.*\byear\b", r"\brevenue (beat|miss|falls|rises)\b",
        r"\beps\b", r"\bprofit (surge|plunge|jump|drop)\b",
        r"\bguidance\b")),
    (EventCategory.MA, (
        r"\bacquires?\b", r"\bacquisition\b", r"\bmerger\b",
        r"\bto buy\b", r"\btakeover\b", r"\bbid for\b",
        r"\bsells? (its )?(stake|division|unit)\b", r"\bspin-?off\b",
        r"\btender offer\b")),
    (EventCategory.LISTING, (
        r"\bipo\b", r"\binitial public offering\b", r"\blists on\b",
        r"\bdelisting\b", r"\bdelisted\b", r"\bsecondary offering\b",
        r"\bspo\b")),
    (EventCategory.DIVIDEND, (
        r"\bdividend\b", r"\bpayout\b", r"\bex-?date\b",
        r"\bshare buyback\b", r"\bbuyback\b", r"\brepurchase\b")),
    (EventCategory.REGULATORY, (
        r"\bsec\b", r"\befma?\b", r"\bregulator", r"\bantitrust\b",
        r"\bfine[sd]?\b", r"\bapproval (for|of)\b", r"\blawsuit\b",
        r"\bsubpoena\b", r"\bban[sned]*\b", r"\bruling\b")),
    (EventCategory.SECURITY, (
        r"\bhack", r"\bbreach\b", r"\bdata (theft|leak)\b",
        r"\bransomware\b", r"\bcyberattack\b", r"\bvulnerability\b")),
    (EventCategory.PARTNERSHIP, (
        r"\bpartnership\b", r"\bpartners with\b", r"\bjoint venture\b",
        r"\bcollaborat", r"\bagreement with\b", r"\bsupply deal\b")),
    (EventCategory.MACRO, (
        r"\bfed\b", r"\bcentral bank\b", r"\binflation\b",
        r"\bcpi\b", r"\bjobless claims\b", r"\bgdp\b",
        r"\binterest rate", r"\brate cut\b", r"\bnon-?farm\b",
        r"\bunemployment\b")),
    (EventCategory.MANAGEMENT, (
        r"\bappoint", r"\bnames? (a )?new\b", r"\bsteps down\b",
        r"\bresigns?\b", r"\bfires?\b", r"\bceo\b.*\b(change|depart)\b",
        r"\bbecomes? (the )?ceo\b")),
    (EventCategory.PRODUCT, (
        r"\blaunche[sd]?\b", r"\bunveils?\b", r"\brelease[sd]? (a )?new\b",
        r"\bnew (model|version|feature)\b")),
)

#: hedging → RUMOR; officialese → CONFIRMED
_RUMOR_PATTERNS = (
    r"\bsources? (say|tell|familiar)\b", r"\breportedly\b",
    r"\brumou?rs?\b", r"\bmight\b.*\bconsidering\b",
    r"\bconsidering (a )?(bid|sale|acquisition)\b",
    r"\bexploring (a )?(sale|deal|options)\b", r"\bsaid to be\b",
    r"\bunconfirmed\b", r"\bcould\b.*\bbid\b",
)
_CONFIRMED_PATTERNS = (
    r"\bconfirms?\b", r"\bannounces?\b", r"\bfiles? (a )?(8-?k|s-?1|10-?k)\b",
    r"\baccording to (the )?(filing|company|exchange)\b",
    r"\bofficial(ly)?\b", r"\bregulators? (approved|cleared)\b",
    r"\bboard (approved|declared)\b", r"\bdeclares?\b",
    r"\breaches? an agreement\b",
)
_SPECULATIVE_PATTERNS = (
    r"\banalysts? (say|expect|believe|forecast)\b",
    r"\baccording to analysts\b", r"\bopinion:\b",
    r"\bcould (rise|fall|drop|surge)\b", r"\bpredicts?\b",
)


def classify_category(text: str) -> tuple[str, float]:
    """Return (category, confidence). Confidence = matched-pattern
    share; default OTHER with 0.0 (explicitly unknown)."""
    low = text.lower()
    best: tuple[EventCategory, int] = (EventCategory.OTHER, 0)
    for category, patterns in _CATEGORY_RULES:
        hits = sum(1 for p in patterns if re.search(p, low))
        if hits > best[1]:
            best = (category, hits)
    if best[1] == 0:
        return EventCategory.OTHER.value, 0.0
    total_patterns = sum(len(p) for _, p in _CATEGORY_RULES)
    confidence = min(1.0, 0.4 + 0.3 * best[1])
    return best[0].value, round(confidence, 4)


def classify_event_class(text: str) -> tuple[str, float]:
    """Rumor beats confirmed when both appear (hedging wins — never
    over-claim); speculative only when no sourcing language exists."""
    low = text.lower()
    rumor_hits = sum(1 for p in _RUMOR_PATTERNS if re.search(p, low))
    confirmed_hits = sum(1 for p in _CONFIRMED_PATTERNS
                         if re.search(p, low))
    spec_hits = sum(1 for p in _SPECULATIVE_PATTERNS
                    if re.search(p, low))
    if rumor_hits and not confirmed_hits:
        return EventClass.RUMOR.value, round(min(1.0, 0.5 + 0.2
                                                 * rumor_hits), 4)
    if rumor_hits and confirmed_hits:
        # contradictory signals → unverified, never silently resolved
        return EventClass.UNVERIFIED.value, 0.3
    if confirmed_hits:
        return EventClass.CONFIRMED.value, round(min(
            1.0, 0.6 + 0.2 * confirmed_hits), 4)
    if spec_hits:
        return EventClass.SPECULATIVE.value, round(min(
            1.0, 0.4 + 0.2 * spec_hits), 4)
    return EventClass.UNVERIFIED.value, 0.0


def classify(text: str) -> dict[str, Any]:
    category, cat_conf = classify_category(text)
    ev_class, ev_conf = classify_event_class(text)
    return {
        "event_category": category,
        "event_category_confidence": cat_conf,
        "event_class": ev_class,
        "event_class_confidence": ev_conf,
        "method": "taxonomy_v1",
        "disclaimer": ("event_class describes sourcing quality, "
                       "not factual truth"),
    }
