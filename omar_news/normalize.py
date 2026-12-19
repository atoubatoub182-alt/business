"""News normalization — stable ids, canonical URLs, timestamps."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .types import NewsItem

_UTM_PREFIXES = ("utm_",)
_STRIP_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref"}
_TITLE_MAX = 500
_EXCERPT_MAX = 2000


def normalize_url(url: str) -> str:
    """Canonical URL: lowercase scheme/host, drop tracking params,
    drop fragment, drop trailing slash (except root)."""
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    if not parts.scheme or not parts.netloc:
        return url.strip()
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _STRIP_PARAMS
        and not k.lower().startswith(_UTM_PREFIXES)
    ]
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                       path, urlencode(query), ""))


def parse_published(value: Any) -> str:
    """Published timestamps → ISO8601 UTC; unparseable → ''."""
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        # RFC 822 (RSS pubDate) → try email utils
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            dt = None
        if dt is None:
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def item_id_for(*, url_norm: str, guid: str, headline: str,
                source_id: str, published_at: str) -> str:
    """Stable identity: url_norm > guid > content hash."""
    seed = (url_norm or guid or
            f"{source_id}|{headline.lower().strip()}|{published_at[:10]}")
    return "ni-" + hashlib.sha256(seed.encode()).hexdigest()[:32]


def normalize_item(raw: Mapping[str, Any], *, source_id: str,
                   provider_id: str = "", fetched_at: str = ""
                   ) -> NewsItem:
    """Raw provider payload → NewsItem. Raises ValueError when the
    headline is missing (never invents one)."""
    headline = str(raw.get("headline") or raw.get("title")
                   or "").strip()
    if not headline:
        raise ValueError("news record has no headline")
    headline = headline[:_TITLE_MAX]
    url = str(raw.get("url") or raw.get("link") or "").strip()
    url_norm = normalize_url(url)
    published = parse_published(raw.get("published_at")
                                or raw.get("published")
                                or raw.get("date"))
    fetched = fetched_at or datetime.now(timezone.utc).isoformat(
        timespec="seconds")
    guid = str(raw.get("guid") or "").strip()
    topics = tuple(str(t).strip().lower()
                   for t in (raw.get("topics") or ())
                   if str(t).strip())
    related = tuple(str(t).strip()
                    for t in (raw.get("related_instruments") or ())
                    if str(t).strip())
    excerpt = str(raw.get("excerpt") or raw.get("summary")
                  or "").strip()[:_EXCERPT_MAX]
    return NewsItem(
        item_id=item_id_for(url_norm=url_norm, guid=guid,
                            headline=headline, source_id=source_id,
                            published_at=published),
        headline=headline,
        url=url, url_norm=url_norm,
        publisher=str(raw.get("publisher") or "").strip(),
        source_id=source_id, provider_id=provider_id,
        published_at=published, fetched_at=fetched,
        excerpt=excerpt,
        language=str(raw.get("language") or "").strip(),
        topics=topics, related_instruments=related,
    )


def title_tokens(headline: str) -> set[str]:
    """Normalized token set for near-duplicate comparison."""
    words = re.findall(r"[a-z0-9]+", headline.lower())
    stop = {"the", "a", "an", "of", "and", "or", "to", "in", "on",
            "for", "with", "at", "by", "as", "is", "are"}
    return {w for w in words if w not in stop and len(w) > 1}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / len(a | b)
