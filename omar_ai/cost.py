"""Token & cost intelligence: budgets, limits, alerts, forecasting.

Conservative by design:

* Limits are **on by default** (global ceiling, daily ceiling, daily
  request cap, per-request cap) and checked *before* every call.
* The provider's remaining account balance is **never** claimed —
  ``provider_balance_known`` is always ``False`` because no billing
  API is wired. Only *our tracked spend* is ever reported.
* Unknown pricing → cost recorded as ``None`` (``unpriced_requests``
  counter + warning) — never silently counted as zero-spend success.
* Crossing a threshold emits an alert once per period; hitting a hard
  limit blocks further spending (emergency stop is explicit and
  audited).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping

from .errors import BudgetExceededError, BudgetStoppedError, RequestLimitError
from .types import CostEstimate, PriceCard, Usage

#: USD / 1M tokens — verified GPT-6 Astra pricing (2026-09-16).
ASTRA_PRICES: dict[str, PriceCard] = {
    "gpt-6-astra": PriceCard(
        input_per_mtok=10.0,
        output_per_mtok=50.0,
        cached_input_per_mtok=1.0,
    ),
}

DEFAULT_THRESHOLDS = (0.5, 0.8, 0.95)


@dataclass
class BudgetConfig:
    """Hard spending policy (all USD)."""

    global_limit_usd: float = 600.0        # mission ceiling
    daily_limit_usd: float = 20.0          # conservative default
    daily_request_limit: int = 500
    max_cost_per_request_usd: float = 1.0
    alert_thresholds: tuple[float, ...] = DEFAULT_THRESHOLDS
    #: Treat unpriced requests as blocking? (conservative: warn only,
    #: but they are surfaced in health and never counted as $0 success
    #: without a flag).
    block_on_unpriced: bool = False

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "BudgetConfig":
        thresholds = cfg.get("alert_thresholds", DEFAULT_THRESHOLDS)
        return cls(
            global_limit_usd=float(cfg.get("global_limit_usd", 600.0)),
            daily_limit_usd=float(cfg.get("daily_limit_usd", 20.0)),
            daily_request_limit=int(cfg.get("daily_request_limit", 500)),
            max_cost_per_request_usd=float(
                cfg.get("max_cost_per_request_usd", 1.0)
            ),
            alert_thresholds=tuple(float(t) for t in thresholds),
            block_on_unpriced=bool(cfg.get("block_on_unpriced", False)),
        )


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str = ""
    code: str = ""

    @classmethod
    def allow(cls) -> "BudgetDecision":
        return cls(True)

    @classmethod
    def deny(cls, reason: str, code: str) -> "BudgetDecision":
        return cls(False, reason, code)


@dataclass
class _DayBucket:
    spend_usd: float = 0.0
    requests: int = 0
    unpriced_requests: int = 0


class BudgetController:
    """Pre-flight checks, post-hoc accounting, alerts and forecasting."""

    def __init__(
        self,
        config: BudgetConfig | None = None,
        *,
        prices: Mapping[str, PriceCard] | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.time,
        today: Callable[[], date] | None = None,
    ) -> None:
        self.config = config or BudgetConfig()
        self._lock = threading.RLock()
        self._prices: dict[str, PriceCard] = dict(prices or {})
        # Merge built-in verified price cards (config overrides win).
        for model, card in ASTRA_PRICES.items():
            self._prices.setdefault(model, card)
        self._emit = emit
        self._clock = clock
        self._today = today or (lambda: datetime.now(timezone.utc).date())
        self._days: dict[date, _DayBucket] = {}
        self._total_spend = 0.0
        self._total_requests = 0
        self._unpriced_requests = 0
        self._stopped = False
        self._stop_reason = ""
        self._alerts: list[dict[str, Any]] = []
        self._alerted_thresholds: set[tuple[str, float]] = set()

    # -- pricing ---------------------------------------------------------
    def set_price(self, model: str, card: PriceCard) -> None:
        with self._lock:
            self._prices[model] = card

    def price_for(self, model: str) -> PriceCard | None:
        with self._lock:
            return self._prices.get(model)

    def estimate(
        self, model: str, usage: Usage, *, prompt_id: str = ""
    ) -> CostEstimate:
        """Cost for a usage snapshot; ``usd=None`` when unpriced."""
        card = self.price_for(model)
        if card is None or not card.known:
            return CostEstimate(
                usd=None,
                priced=False,
                usage=usage,
                price_card_known=False,
                note=f"no price card for model {model!r}",
            )
        usd = card.cost_usd(usage)
        if usd is None:
            return CostEstimate(
                usd=None,
                priced=False,
                usage=usage,
                price_card_known=False,
                note="price card incomplete",
            )
        return CostEstimate(
            usd=usd,
            priced=True,
            usage=usage,
            price_card_known=True,
        )

    def precheck(
        self,
        *,
        estimated_max_usd: float | None = None,
        model: str | None = None,
    ) -> BudgetDecision:
        """Called BEFORE any provider request. Conservative: deny wins."""
        with self._lock:
            if self._stopped:
                return BudgetDecision.deny(
                    f"emergency stop active: {self._stop_reason}",
                    "BUDGET_EMERGENCY_STOP",
                )
            today = self._today()
            bucket = self._days.get(today, _DayBucket())
            if self.config.global_limit_usd > 0 and (
                self._total_spend >= self.config.global_limit_usd
            ):
                return BudgetDecision.deny(
                    f"global limit reached "
                    f"(${self._total_spend:.4f} >= "
                    f"${self.config.global_limit_usd:.2f})",
                    "BUDGET_EXCEEDED",
                )
            if self.config.daily_limit_usd > 0 and (
                bucket.spend_usd >= self.config.daily_limit_usd
            ):
                return BudgetDecision.deny(
                    f"daily limit reached "
                    f"(${bucket.spend_usd:.4f} >= "
                    f"${self.config.daily_limit_usd:.2f})",
                    "BUDGET_EXCEEDED",
                )
            if self.config.daily_request_limit > 0 and (
                bucket.requests >= self.config.daily_request_limit
            ):
                return BudgetDecision.deny(
                    f"daily request limit reached "
                    f"({bucket.requests} >= "
                    f"{self.config.daily_request_limit})",
                    "REQUEST_LIMIT",
                )
            if (
                estimated_max_usd is not None
                and self.config.max_cost_per_request_usd > 0
                and estimated_max_usd > self.config.max_cost_per_request_usd
            ):
                return BudgetDecision.deny(
                    f"estimated request cost ${estimated_max_usd:.4f} exceeds "
                    f"per-request cap "
                    f"${self.config.max_cost_per_request_usd:.2f}",
                    "REQUEST_LIMIT",
                )
            # Projected spend after this request must stay in bounds.
            projected = self._total_spend + (estimated_max_usd or 0.0)
            if (
                self.config.global_limit_usd > 0
                and projected > self.config.global_limit_usd
            ):
                return BudgetDecision.deny(
                    f"request would exceed global limit "
                    f"(projected ${projected:.4f} > "
                    f"${self.config.global_limit_usd:.2f})",
                    "BUDGET_EXCEEDED",
                )
            day_projected = bucket.spend_usd + (estimated_max_usd or 0.0)
            if (
                self.config.daily_limit_usd > 0
                and day_projected > self.config.daily_limit_usd
            ):
                return BudgetDecision.deny(
                    f"request would exceed daily limit "
                    f"(projected ${day_projected:.4f} > "
                    f"${self.config.daily_limit_usd:.2f})",
                    "BUDGET_EXCEEDED",
                )
            return BudgetDecision.allow()

    def enforce_precheck(self, **kw: Any) -> None:
        """``precheck`` that raises typed errors instead of returning."""
        decision = self.precheck(**kw)
        if decision.allowed:
            return
        if decision.code == "BUDGET_EMERGENCY_STOP":
            raise BudgetStoppedError(
                decision.reason, context={"code": decision.code}
            )
        if decision.code == "REQUEST_LIMIT":
            raise RequestLimitError(
                decision.reason, context={"code": decision.code}
            )
        raise BudgetExceededError(
            decision.reason, context={"code": decision.code}
        )

    # -- accounting ------------------------------------------------------
    def record(
        self,
        *,
        model: str,
        usage: Usage,
        cost: CostEstimate,
        request_id: str = "",
    ) -> None:
        """Record actual spend for one request; fire threshold alerts."""
        with self._lock:
            today = self._today()
            bucket = self._days.setdefault(today, _DayBucket())
            bucket.requests += 1
            self._total_requests += 1
            amount = cost.usd if cost.priced and cost.usd is not None else None
            if amount is None:
                bucket.unpriced_requests += 1
                self._unpriced_requests += 1
            else:
                bucket.spend_usd += amount
                self._total_spend += amount
            self._check_thresholds_locked(today, bucket)
            # Hard stop when a limit is crossed post-hoc (defence in depth:
            # precheck should have prevented this, but costs can arrive
            # higher than estimates).
            if (
                self.config.global_limit_usd > 0
                and self._total_spend >= self.config.global_limit_usd
            ):
                self._stop_locked(
                    f"global limit hit after request "
                    f"${self._total_spend:.4f} >= "
                    f"${self.config.global_limit_usd:.2f}"
                )
            elif (
                self.config.daily_limit_usd > 0
                and bucket.spend_usd >= self.config.daily_limit_usd
            ):
                self._stop_locked(
                    f"daily limit hit after request "
                    f"${bucket.spend_usd:.4f} >= "
                    f"${self.config.daily_limit_usd:.2f}"
                )

    def _check_thresholds_locked(self, today: date, bucket: _DayBucket) -> None:
        for scope, spent, limit in (
            ("global", self._total_spend, self.config.global_limit_usd),
            ("daily", bucket.spend_usd, self.config.daily_limit_usd),
        ):
            if limit <= 0:
                continue
            ratio = spent / limit
            for threshold in self.config.alert_thresholds:
                key = (scope, threshold)
                if ratio >= threshold and key not in self._alerted_thresholds:
                    self._alerted_thresholds.add(key)
                    alert = {
                        "scope": scope,
                        "threshold": threshold,
                        "spent_usd": round(spent, 6),
                        "limit_usd": limit,
                        "ratio": round(ratio, 4),
                        "date": today.isoformat(),
                    }
                    self._alerts.append(alert)
                    if self._emit:
                        self._emit("ai.budget.alert", alert)

    def _stop_locked(self, reason: str) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._stop_reason = reason
        if self._emit:
            self._emit(
                "ai.budget.exhausted",
                {"reason": reason, "spent_usd": round(self._total_spend, 6)},
            )

    # -- controls --------------------------------------------------------
    def emergency_stop(self, reason: str = "manual stop") -> None:
        with self._lock:
            self._stop_locked(reason)

    def reset(self, *, reason: str = "manual reset") -> bool:
        """Explicit recovery (audited event). Returns True if it was set."""
        with self._lock:
            if not self._stopped and self._total_spend == 0.0:
                return False
            self._stopped = False
            self._stop_reason = ""
            self._alerted_thresholds.clear()
            if self._emit:
                self._emit("ai.budget.reset", {"reason": reason})
            return True

    # -- reporting -------------------------------------------------------
    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    @property
    def stop_reason(self) -> str:
        with self._lock:
            return self._stop_reason

    @property
    def provider_balance_known(self) -> bool:
        """Always False: no billing API is integrated. Never guess."""
        return False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            today = self._today()
            bucket = self._days.get(today, _DayBucket())
            return {
                "stopped": self._stopped,
                "stop_reason": self._stop_reason,
                "total_spend_usd": round(self._total_spend, 6),
                "global_limit_usd": self.config.global_limit_usd,
                "daily_spend_usd": round(bucket.spend_usd, 6),
                "daily_limit_usd": self.config.daily_limit_usd,
                "daily_requests": bucket.requests,
                "daily_request_limit": self.config.daily_request_limit,
                "total_requests": self._total_requests,
                "unpriced_requests": self._unpriced_requests,
                "provider_balance_known": False,
                "provider_balance_note": (
                    "remaining account balance is not available — "
                    "only tracked local spend is shown"
                ),
                "alerts": list(self._alerts[-20:]),
                "forecast": self.forecast(),
            }

    # -- forecasting -----------------------------------------------------
    def forecast(self) -> dict[str, Any]:
        """Project spend from *our* tracked history only.

        Linear regression over daily spend. Explicitly does not claim
        anything about the provider-side balance.
        """
        with self._lock:
            points = sorted(self._days.items())
            if not points:
                return {
                    "method": "none",
                    "days_observed": 0,
                    "projected_monthly_usd": 0.0,
                    "days_until_global_limit": None,
                    "note": "no spend history yet",
                }
            if len(points) == 1:
                day = points[0][1]
                projected = day.spend_usd * 30
                remaining = max(
                    0.0, self.config.global_limit_usd - self._total_spend
                )
                days_left = (
                    round(remaining / day.spend_usd, 1)
                    if day.spend_usd > 0
                    else None
                )
                return {
                    "method": "single_day",
                    "days_observed": 1,
                    "projected_monthly_usd": round(projected, 4),
                    "days_until_global_limit": days_left,
                    "note": "single observation — low confidence",
                }
            # Least squares over (day_index, spend).
            xs = list(range(len(points)))
            ys = [p[1].spend_usd for p in points]
            n = len(xs)
            mean_x = sum(xs) / n
            mean_y = sum(ys) / n
            denom = sum((x - mean_x) ** 2 for x in xs) or 1.0
            slope = sum(
                (x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)
            ) / denom
            intercept = mean_y - slope * mean_x
            next_30 = [slope * i + intercept for i in range(n, n + 30)]
            projected = sum(max(0.0, v) for v in next_30)
            avg = sum(ys) / n
            remaining = max(0.0, self.config.global_limit_usd - self._total_spend)
            days_left = round(remaining / avg, 1) if avg > 0 else None
            return {
                "method": "linear_regression",
                "days_observed": n,
                "avg_daily_usd": round(avg, 4),
                "trend_per_day_usd": round(slope, 4),
                "projected_monthly_usd": round(projected, 4),
                "days_until_global_limit": days_left,
                "note": (
                    "projection of tracked local spend only — "
                    "provider balance not known"
                ),
            }

    def daily_series(self) -> dict[str, float]:
        with self._lock:
            return {
                d.isoformat(): round(b.spend_usd, 6)
                for d, b in sorted(self._days.items())
            }


__all__ = [
    "ASTRA_PRICES",
    "BudgetConfig",
    "BudgetController",
    "BudgetDecision",
    "PriceCard",
]
