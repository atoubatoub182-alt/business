"""Alert rules evaluated on ingest — keyword, entity, event-class
and sentiment triggers. Rules are data, evaluation is deterministic."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .store import NewsStore
from .types import NewsItem


class AlertService:
    def __init__(self, store: NewsStore, *,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._rules: list[dict[str, Any]] = []

    # -- rules ------------------------------------------------------------
    def add_rule(self, rule_id: str, *,
                 keywords: Sequence[str] = (),
                 instruments: Sequence[str] = (),
                 event_classes: Sequence[str] = (),
                 min_abs_sentiment: float | None = None,
                 severity: str = "info") -> dict[str, Any]:
        if not rule_id:
            raise ValueError("rule_id required")
        if severity not in ("info", "warning", "critical"):
            raise ValueError("severity must be info|warning|critical")
        if not (keywords or instruments or event_classes
                or min_abs_sentiment is not None):
            raise ValueError("rule needs at least one condition")
        rule = {
            "rule_id": rule_id,
            "keywords": tuple(k.lower() for k in keywords),
            "instruments": tuple(instruments),
            "event_classes": tuple(event_classes),
            "min_abs_sentiment": min_abs_sentiment,
            "severity": severity,
        }
        self._rules = [r for r in self._rules
                       if r["rule_id"] != rule_id] + [rule]
        return {"rule_id": rule_id, "active": True}

    def rules(self) -> list[dict[str, Any]]:
        return [{"rule_id": r["rule_id"], "severity": r["severity"],
                 "keywords": list(r["keywords"]),
                 "instruments": list(r["instruments"]),
                 "event_classes": list(r["event_classes"]),
                 "min_abs_sentiment": r["min_abs_sentiment"]}
                for r in self._rules]

    # -- evaluation -------------------------------------------------------
    def evaluate(self, item: NewsItem, *,
                 instrument_ids: Sequence[str] = (),
                 cluster_id: str = "") -> list[dict[str, Any]]:
        """Return alerts raised for this item (persisted)."""
        raised: list[dict[str, Any]] = []
        text = f"{item.headline} {item.excerpt}".lower()
        now = self._now().isoformat(timespec="seconds")
        for rule in self._rules:
            reason = self._matches(rule, item, text, instrument_ids)
            if reason is None:
                continue
            alert_id = "al-" + hashlib.sha256(
                f"{rule['rule_id']}|{item.item_id}".encode()
            ).hexdigest()[:32]
            row = {
                "alert_id": alert_id,
                "rule_id": rule["rule_id"],
                "item_id": item.item_id,
                "cluster_id": cluster_id,
                "message": f"{rule['rule_id']}: {reason} — "
                           f"{item.headline[:160]}",
                "severity": rule["severity"],
                "created_at": now,
            }
            try:
                self._store.insert_alert(row)
                raised.append(row)
            except Exception:                 # noqa: BLE001 — dup alert
                pass
        return raised

    @staticmethod
    def _matches(rule: Mapping[str, Any], item: NewsItem, text: str,
                 instrument_ids: Sequence[str]) -> str | None:
        for kw in rule["keywords"]:
            if kw in text:
                return f"keyword '{kw}'"
        for inst in rule["instruments"]:
            if inst in instrument_ids or inst in \
                    item.related_instruments:
                return f"instrument '{inst}'"
        if item.event_class and item.event_class in rule["event_classes"]:
            return f"event_class '{item.event_class}'"
        min_abs = rule["min_abs_sentiment"]
        if min_abs is not None and item.sentiment_score is not None \
                and abs(item.sentiment_score) >= min_abs:
            return (f"sentiment {item.sentiment_score} "
                    f">= ±{min_abs}")
        return None

    def list_alerts(self, *, rule_id: str = "",
                    limit: int = 100) -> list[dict[str, Any]]:
        from omar_data.types import FilterSpec
        filters: Sequence[FilterSpec] = ()
        if rule_id:
            filters = (FilterSpec("rule_id", value=rule_id),)
        return self._store.list_alerts(filters=filters, limit=limit)
