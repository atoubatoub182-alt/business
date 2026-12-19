"""Lexicon sentiment — deterministic, offline, honest coverage.

Score in [-1, 1]; when no lexicon term matches the score is None
(abstain) and the item counts as uncovered — never a fake 0.0.
"""

from __future__ import annotations

import re
from typing import Any

POSITIVE = frozenset((
    "surge", "surges", "surged", "rally", "rallies", "gain", "gains",
    "gained", "jump", "jumps", "jumped", "beat", "beats", "exceed",
    "exceeds", "record", "high", "upgrade", "upgrades", "bullish",
    "profit", "profits", "growth", "grow", "expand", "expands",
    "win", "wins", "approval", "approved", "breakthrough", "strong",
    "outperform", "buy", "accumulate", "dividend increase", "boost",
    "boosts", "rebound", "rebounds", "recovery", "recover",
))
NEGATIVE = frozenset((
    "plunge", "plunges", "plunged", "sink", "sinks", "slump",
    "slumps", "fall", "falls", "fell", "drop", "drops", "dropped",
    "miss", "misses", "missed", "cut", "cuts", "downgrade",
    "downgrades", "bearish", "loss", "losses", "lawsuit", "probe",
    "investigation", "fraud", "hack", "breach", "recall", "weak",
    "underperform", "sell", "default", "bankruptcy", "layoff",
    "layoffs", "warning", "warns", "risk", "risks", "decline",
    "declines", "volatile", "uncertainty", "fail", "fails",
    "blocked", "ban", "banned", "fine", "fined",
))

_NEGATORS = frozenset(("not", "no", "never", "without", "isn't",
                      "wasn't", "won't", "cannot", "hardly"))


class SentimentAnalyzer:
    method = "lexicon_v1"

    def analyze(self, headline: str, excerpt: str = ""
                ) -> dict[str, Any]:
        """Returns {score, label, method, hits} — score is None when
        no lexicon term matches (abstention, not neutrality)."""
        text = f"{headline} {excerpt}".lower()
        tokens = re.findall(r"[a-z']+", text)
        pos_hits: list[str] = []
        neg_hits: list[str] = []
        for i, tok in enumerate(tokens):
            negated = i > 0 and tokens[i - 1] in _NEGATORS
            if tok in POSITIVE:
                (neg_hits if negated else pos_hits).append(tok)
            elif tok in NEGATIVE:
                (pos_hits if negated else neg_hits).append(tok)
        # multi-word phrases (checked on raw text)
        for phrase in POSITIVE:
            if " " in phrase and phrase in text:
                pos_hits.append(phrase)
        for phrase in NEGATIVE:
            if " " in phrase and phrase in text:
                neg_hits.append(phrase)
        if not pos_hits and not neg_hits:
            return {"score": None, "label": "uncovered",
                    "method": self.method, "hits": []}
        total = len(pos_hits) + len(neg_hits)
        raw = (len(pos_hits) - len(neg_hits)) / total
        score = round(max(-1.0, min(1.0, raw)), 4)
        if score > 0.1:
            label = "positive"
        elif score < -0.1:
            label = "negative"
        else:
            label = "mixed"
        return {"score": score, "label": label,
                "method": self.method,
                "hits": sorted(set(pos_hits + neg_hits))[:20]}
