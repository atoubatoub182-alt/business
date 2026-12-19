"""Deduplication — exact (canonical URL) and near-duplicate
(title similarity) across sources."""

from __future__ import annotations

from typing import Any

from .normalize import jaccard, title_tokens
from .types import NewsItem


class DedupResult:
    def __init__(self, *, exact: NewsItem | None = None,
                 near: NewsItem | None = None) -> None:
        self.exact = exact
        self.near = near

    @property
    def is_duplicate(self) -> bool:
        return self.exact is not None or self.near is not None


class DedupService:
    def __init__(self, *, near_threshold: float = 0.85,
                 near_min_tokens: int = 4) -> None:
        self.near_threshold = near_threshold
        self.near_min_tokens = near_min_tokens

    def check(self, candidate: NewsItem, *,
              existing_url_norm: dict[str, NewsItem],
              existing_titles: list[tuple[NewsItem, set[str]]]
              ) -> DedupResult:
        """Exact: same canonical URL (or same guid-derived id).
        Near: Jaccard(title tokens) >= threshold vs any existing
        non-archived item. Exact always wins over near."""
        if candidate.url_norm and candidate.url_norm in existing_url_norm:
            return DedupResult(
                exact=existing_url_norm[candidate.url_norm])
        if not candidate.headline:
            return DedupResult()
        tokens = title_tokens(candidate.headline)
        if len(tokens) < self.near_min_tokens:
            return DedupResult()          # too short to judge — keep
        best: tuple[float, NewsItem] | None = None
        for item, other_tokens in existing_titles:
            score = jaccard(tokens, other_tokens)
            if best is None or score > best[0]:
                best = (score, item)
        if best and best[0] >= self.near_threshold:
            return DedupResult(near=best[1])
        return DedupResult()
