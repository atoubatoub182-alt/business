"""Acquisition orchestration — the 14-stage pipeline.

Request creation → provider selection → capability validation →
request validation → rate-limit check → acquisition → raw response
validation → normalization → quality assessment → provenance →
duplicate/conflict detection → persistent storage → event publication
→ result reporting.

Guarantees: per-provider failure isolation (partial success), bounded
retries with backoff, cooperative cancellation, request deduplication
+ idempotency keys, correlation ids on every operation, and job
history. One provider's failure never destroys another's results;
partial results are reported, never silently discarded.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .errors import (
    AcquireError,
    EmergencyStopError,
    ProviderRateLimitError,
    ProviderQuotaExceededError,
    RequestValidationError,
)
from .freshness import FreshnessTracker
from .instruments import Instrument, InstrumentRegistry
from .normalization import Normalizer, NormalizationReport
from .observability import AcquireMonitor
from .providers.base import (
    DataProvider,
    classify_http_status,
    normalize_provider_error,
)
from .providers.registry import ProviderRegistry
from .quality import QualityEngine, content_hash
from .ratelimit import RateLimiter, backoff_delay
from .types import (
    DataCategory,
    DataLatency,
    JobStatus,
    ProviderResult,
    QualityStatus,
    RawRecord,
    SourceMeta,
)

Clock = Callable[[], float]
EventSink = Callable[[str, Mapping[str, Any]], None]

# event names (project convention: dot-namespaced, lowercase)
EVT_STARTED = "acquisition.started"
EVT_COMPLETED = "acquisition.completed"
EVT_PARTIAL = "acquisition.partial"
EVT_FAILED = "acquisition.failed"
EVT_PROVIDER_STATUS = "provider.status_changed"
EVT_DATA_UPDATED = "data.updated"
EVT_QUALITY_WARNING = "data.quality_warning"
EVT_CONFLICT = "data.conflict_detected"
EVT_BECAME_STALE = "data.became_stale"


@dataclass
class AcquisitionRequest:
    """One unit of acquisition work."""

    category: DataCategory
    #: instrument for market/fundamental/filing requests
    instrument: Instrument | None = None
    #: free-form query params (news query, macro indicator, …)
    query: dict[str, Any] = field(default_factory=dict)
    start: str = ""
    end: str = ""
    interval: str = "1d"
    provider_id: str = ""            # pin a provider (else auto-select)
    force: bool = False              # ignore freshness gate
    use_cache: bool = True
    max_retries: int = 2

    def dedup_key(self) -> str:
        """Deterministic request identity for dedup/idempotency."""
        iid = self.instrument.instrument_id if self.instrument else ""
        q = "|".join(
            f"{k}={self.query[k]}" for k in sorted(self.query)
        )
        return (
            f"{self.category.value}|{iid}|{self.start}|{self.end}"
            f"|{self.interval}|{q}"
        )


@dataclass
class RequestOutcome:
    request: AcquisitionRequest
    status: JobStatus
    provider_id: str = ""
    records: list[dict[str, Any]] = field(default_factory=list)
    stored: int = 0
    duplicates: int = 0
    quality: str = ""
    provenance: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    error_code: str = ""
    attempts: int = 0
    from_cache: bool = False
    latency_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status is JobStatus.COMPLETED

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.request.category.value,
            "status": self.status.value,
            "provider_id": self.provider_id,
            "records": len(self.records),
            "stored": self.stored,
            "duplicates": self.duplicates,
            "quality": self.quality,
            "error": self.error[:300],
            "error_code": self.error_code,
            "attempts": self.attempts,
            "from_cache": self.from_cache,
            "latency_ms": round(self.latency_ms, 3),
        }


@dataclass
class JobReport:
    job_id: str
    correlation_id: str
    idempotency_key: str
    status: JobStatus
    outcomes: list[RequestOutcome]
    started_at: str
    finished_at: str = ""
    error: str = ""
    #: when replaying an idempotent job: counts from history
    replayed_counts: dict[str, int] | None = None

    @property
    def counts(self) -> dict[str, int]:
        if self.replayed_counts is not None:
            return dict(self.replayed_counts)
        return {
            "total": len(self.outcomes),
            "completed": sum(
                1 for o in self.outcomes if o.status is JobStatus.COMPLETED
            ),
            "failed": sum(
                1 for o in self.outcomes
                if o.status is JobStatus.FAILED
            ),
            "cached": sum(1 for o in self.outcomes if o.from_cache),
            "records": sum(len(o.records) for o in self.outcomes),
            "stored": sum(o.stored for o in self.outcomes),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "correlation_id": self.correlation_id,
            "idempotency_key": self.idempotency_key,
            "status": self.status.value,
            "counts": self.counts,
            "outcomes": [o.as_dict() for o in self.outcomes],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error[:300],
        }


class AcquisitionEngine:
    """Runs acquisition requests through the full pipeline."""

    def __init__(
        self,
        *,
        registry: ProviderRegistry,
        instruments: InstrumentRegistry,
        normalizer: Normalizer,
        quality: QualityEngine,
        freshness: FreshnessTracker,
        limiter: RateLimiter,
        monitor: AcquireMonitor,
        store: Any,                    # AcquisitionStore
        cache: Any = None,             # omar_data DataCache | None
        provenance: Any = None,        # ProvenanceAttacher | None
        emit: EventSink | None = None,
        clock: Clock = time.monotonic,
        wall_clock: Clock = time.time,
    ) -> None:
        self._registry = registry
        self._instruments = instruments
        self._norm = normalizer
        self._quality = quality
        self._freshness = freshness
        self._limiter = limiter
        self._monitor = monitor
        self._store = store
        self._cache = cache
        self._provenance = provenance
        self._emit_raw = emit
        self._clock = clock
        self._wall = wall_clock
        self._cancel = threading.Event()
        self._inflight: dict[str, threading.Event] = {}
        self._lock = threading.RLock()
        self._jobs: list[JobReport] = []

    # -- events ------------------------------------------------------------
    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._emit_raw:
            try:
                self._emit_raw(topic, dict(payload))
            except Exception:  # noqa: BLE001 - events must not break pipeline
                pass

    # -- cancellation ------------------------------------------------------
    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def reset_cancel(self) -> None:
        self._cancel.clear()

    # -- public API --------------------------------------------------------
    def run(
        self,
        requests: Sequence[AcquisitionRequest],
        *,
        correlation_id: str = "",
        idempotency_key: str = "",
        timeout_seconds: float = 60.0,
        force: bool = False,
    ) -> JobReport:
        """Execute a batch job with per-request failure isolation."""
        if not requests:
            raise RequestValidationError("job requires at least one request")
        correlation_id = correlation_id or uuid.uuid4().hex[:16]
        job_id = f"job-{correlation_id}"
        started = datetime.now(timezone.utc).isoformat()
        deadline = self._clock() + timeout_seconds

        self._emit(EVT_STARTED, {
            "job_id": job_id,
            "correlation_id": correlation_id,
            "requests": len(requests),
        })

        # idempotency: identical completed job short-circuits
        if idempotency_key and not force:
            prior = self._store.find_job_by_idempotency(idempotency_key)
            if prior and prior.get("status") == JobStatus.COMPLETED.value:
                try:
                    counts = json.loads(str(prior.get("counts") or "{}"))
                except (TypeError, ValueError):
                    counts = {}
                report = JobReport(
                    job_id=job_id,
                    correlation_id=correlation_id,
                    idempotency_key=idempotency_key,
                    status=JobStatus.COMPLETED,
                    outcomes=[],
                    started_at=str(prior.get("started_at", started)),
                    finished_at=str(prior.get("finished_at", "")),
                    error="",
                    replayed_counts=counts if counts else None,
                )
                self._emit(EVT_COMPLETED, {
                    "job_id": job_id,
                    "correlation_id": correlation_id,
                    "idempotent_replay": True,
                })
                return report

        outcomes: list[RequestOutcome] = []
        seen_keys: set[str] = set()
        for req in requests:
            if self._cancel.is_set():
                outcomes.append(RequestOutcome(
                    request=req, status=JobStatus.CANCELLED,
                    error="cancelled",
                    error_code="ACQUISITION_CANCELLED",
                ))
                continue
            if self._clock() > deadline:
                outcomes.append(RequestOutcome(
                    request=req, status=JobStatus.FAILED,
                    error="job deadline exceeded",
                    error_code="ACQUISITION_TIMEOUT",
                ))
                continue
            key = req.dedup_key()
            if key in seen_keys and not req.force:
                outcomes.append(RequestOutcome(
                    request=req, status=JobStatus.COMPLETED,
                    duplicates=1,
                    error="duplicate request in job (deduplicated)",
                ))
                continue
            seen_keys.add(key)
            outcome = self._execute_one(req, correlation_id, deadline)
            outcomes.append(outcome)
            # global emergency stop: isolate + stop issuing new work
            if outcome.error_code == "EMERGENCY_STOP":
                for rest in requests[len(outcomes):]:
                    outcomes.append(RequestOutcome(
                        request=rest, status=JobStatus.FAILED,
                        error="emergency stop active",
                        error_code="EMERGENCY_STOP",
                    ))
                break

        ok = sum(1 for o in outcomes if o.status is JobStatus.COMPLETED)
        failed = sum(1 for o in outcomes if o.status is JobStatus.FAILED)
        cancelled = sum(
            1 for o in outcomes if o.status is JobStatus.CANCELLED
        )
        if failed == 0 and cancelled == 0:
            status = JobStatus.COMPLETED
            topic = EVT_COMPLETED
        elif ok == 0 and cancelled == 0:
            status = JobStatus.FAILED
            topic = EVT_FAILED
        elif cancelled and not ok:
            status = JobStatus.CANCELLED
            topic = EVT_FAILED
        else:
            status = JobStatus.PARTIAL
            topic = EVT_PARTIAL

        finished = datetime.now(timezone.utc).isoformat()
        report = JobReport(
            job_id=job_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            status=status,
            outcomes=outcomes,
            started_at=started,
            finished_at=finished,
            error="" if ok else "all requests failed",
        )
        with self._lock:
            self._jobs.append(report)
        try:
            self._store.record_job(
                job_id=job_id,
                status=status,
                correlation_id=correlation_id,
                counts=report.counts,
                errors=[o.error for o in outcomes if o.error][:20],
                idempotency_key=idempotency_key,
                started_at=started,
                finished_at=finished,
            )
        except Exception:  # noqa: BLE001 - history must not kill the job
            pass
        self._monitor.record_job(
            {"job_id": job_id, "status": status.value,
             **report.counts}
        )
        self._emit(topic, {
            "job_id": job_id,
            "correlation_id": correlation_id,
            "status": status.value,
            **report.counts,
        })
        return report

    # -- single request ----------------------------------------------------
    def _execute_one(
        self, req: AcquisitionRequest, correlation_id: str,
        deadline: float,
    ) -> RequestOutcome:
        t0 = self._clock()
        outcome = RequestOutcome(request=req, status=JobStatus.PENDING)

        # stage 8a: freshness gate (conditional refresh)
        fkey = self._freshness_key(req)
        if (
            not req.force
            and req.use_cache
            and not self._freshness.should_refresh(
                fkey, category=req.category, force=req.force
            )
        ):
            cached = self._read_cache(req)
            if cached is not None:
                outcome.status = JobStatus.COMPLETED
                outcome.from_cache = True
                outcome.records = cached
                outcome.quality = QualityStatus.VALIDATED.value
                outcome.latency_ms = (self._clock() - t0) * 1000
                self._monitor.record_cache(True)
                self._monitor.record_category(
                    req.category, ok=True, records=len(cached)
                )
                return outcome
        self._monitor.record_cache(False)

        # stage 2+3: provider selection & capability validation
        try:
            provider = self._select_provider(req)
        except AcquireError as exc:
            outcome.status = JobStatus.FAILED
            outcome.error = str(exc)
            outcome.error_code = exc.code
            outcome.latency_ms = (self._clock() - t0) * 1000
            self._monitor.record_category(req.category, ok=False)
            self._emit(EVT_FAILED, {
                "correlation_id": correlation_id,
                "category": req.category.value,
                "error": exc.code,
            })
            return outcome
        outcome.provider_id = provider.provider_id

        # stage 4: request validation (light — providers re-validate)
        try:
            self._validate_request(req)
        except AcquireError as exc:
            outcome.status = JobStatus.FAILED
            outcome.error = str(exc)
            outcome.error_code = exc.code
            return outcome

        # stage 5-6-7: rate limit -> acquire (retries) -> raw validation
        attempts = 0
        last_error: AcquireError | None = None
        result: ProviderResult | None = None
        last_latency = 0.0
        pre_call_total = provider.health.total_requests
        while attempts <= max(0, req.max_retries):
            if self._cancel.is_set():
                outcome.status = JobStatus.CANCELLED
                outcome.error = "cancelled"
                outcome.error_code = "ACQUISITION_CANCELLED"
                return outcome
            attempts += 1
            outcome.attempts = attempts
            try:
                self._limiter.acquire(
                    provider.provider_id,
                    deadline=min(deadline, self._clock() + 30.0),
                )
                with self._limiter.slot(provider.provider_id):
                    call_t0 = time.perf_counter()
                    result = self._call_provider(provider, req)
                    last_latency = (time.perf_counter() - call_t0) * 1000
                self._monitor.record_provider_call(
                    provider.provider_id, latency_ms=last_latency, ok=True
                )
                last_error = None
                break
            except (
                ProviderRateLimitError,
                ProviderQuotaExceededError,
            ) as exc:
                self._monitor.record_rate_limited(provider.provider_id)
                last_error = exc
                if isinstance(exc, ProviderRateLimitError):
                    retry_after = exc.retry_after or backoff_delay(attempts)
                    self._limiter.penalize(
                        provider.provider_id, retry_after
                    )
                if attempts > req.max_retries:
                    break
                if self._clock() > deadline:
                    break
                # honor Retry-After when given; else exponential backoff
                wait = exc.retry_after or backoff_delay(
                    attempts - 1, base=0.25
                )
                time.sleep(min(max(wait, 0.0), 1.0))
            except AcquireError as exc:
                self._monitor.record_provider_call(
                    provider.provider_id, latency_ms=0.0, ok=False
                )
                last_error = exc
                if isinstance(exc, EmergencyStopError):
                    break
                retryable = exc.code in (
                    "PROVIDER_TIMEOUT", "PROVIDER_TRANSPORT",
                    "PROVIDER_HTTP", "PROVIDER_CALL_FAILED",
                )
                if not retryable or attempts > req.max_retries:
                    break
                wait = backoff_delay(attempts - 1, base=0.25)
                if self._clock() + wait > deadline:
                    break
                time.sleep(min(wait, 1.0))
            except Exception as exc:  # noqa: BLE001 - isolation boundary
                last_error = normalize_provider_error(
                    exc, provider_id=provider.provider_id
                )
                self._monitor.record_provider_call(
                    provider.provider_id, latency_ms=0.0, ok=False
                )
                break

        outcome.attempts = attempts
        if result is None and last_error is not None:
            provider.record_failure(str(last_error))
            self._monitor.set_provider_status(
                provider.provider_id, provider.health.status
            )
            self._emit(EVT_PROVIDER_STATUS, {
                "provider_id": provider.provider_id,
                "status": provider.health.status.value,
                "reason": str(last_error)[:120],
                "correlation_id": correlation_id,
            })
            outcome.status = JobStatus.FAILED
            outcome.error = str(last_error)
            outcome.error_code = last_error.code
            outcome.latency_ms = (self._clock() - t0) * 1000
            self._monitor.record_category(req.category, ok=False)
            try:
                self._freshness.record_attempt(
                    fkey, status="error",
                    error=f"{last_error.code}: {last_error}",
                )
                self._freshness.arm_refresh_gap(
                    fkey, category=req.category
                )
                self._write_freshness(fkey)
            except Exception:  # noqa: BLE001 - bookkeeping only
                pass
            self._emit(EVT_FAILED, {
                "correlation_id": correlation_id,
                "category": req.category.value,
                "provider_id": provider.provider_id,
                "error": last_error.code,
            })
            return outcome

        assert result is not None
        if provider.health.total_requests == pre_call_total:
            # provider did not self-record -> engine drives the ladder
            provider.record_success(latency_ms=last_latency)
        else:
            # provider self-recorded during the call (single count)
            provider.note_latency(last_latency)
        self._monitor.set_provider_status(
            provider.provider_id, provider.health.status
        )

        # stage 8b: raw response validation
        if not isinstance(result, ProviderResult) or not isinstance(
            result.records, tuple
        ):
            outcome.status = JobStatus.FAILED
            outcome.error = "provider returned malformed result"
            outcome.error_code = "PROVIDER_PROTOCOL"
            return outcome

        # stages 9-13: normalize -> quality -> provenance -> dedup ->
        # store -> events
        try:
            self._process_records(
                req, result, outcome, correlation_id
            )
        except AcquireError as exc:
            outcome.status = JobStatus.FAILED
            outcome.error = str(exc)
            outcome.error_code = exc.code
            outcome.latency_ms = (self._clock() - t0) * 1000
            self._monitor.record_category(req.category, ok=False)
            return outcome

        outcome.status = JobStatus.COMPLETED
        outcome.latency_ms = (self._clock() - t0) * 1000
        self._monitor.record_category(
            req.category, ok=True, records=len(outcome.records)
        )
        self._freshness.record_success(
            fkey, newest_record_ts=self._wall()
        )
        self._freshness.arm_refresh_gap(fkey, category=req.category)
        self._write_freshness(fkey)
        self._write_cache(req, outcome.records)
        self._emit(EVT_DATA_UPDATED, {
            "correlation_id": correlation_id,
            "category": req.category.value,
            "instrument_id": (
                req.instrument.instrument_id if req.instrument else ""
            ),
            "provider_id": provider.provider_id,
            "records": len(outcome.records),
            "stored": outcome.stored,
        })
        return outcome

    # -- helpers -----------------------------------------------------------
    def _select_provider(self, req: AcquisitionRequest) -> DataProvider:
        if req.provider_id:
            p = self._registry.get(req.provider_id)
            avail = p.availability()
            if not p.is_configured or not avail.usable:
                raise AcquireError(
                    "requested provider is not usable",
                    code="PROVIDER_UNAVAILABLE",
                    context={
                        "provider_id": p.provider_id,
                        "reasons": list(avail.reasons),
                    },
                )
            if not p.metadata.capabilities.serves(
                category=req.category,
                asset_class=(
                    req.instrument.asset_class if req.instrument else None
                ),
            ):
                raise AcquireError(
                    "provider lacks requested capability",
                    code="PROVIDER_CAPABILITY",
                    context={"provider_id": p.provider_id,
                             "category": req.category.value},
                )
            return p
        p = self._registry.select(
            category=req.category,
            asset_class=(
                req.instrument.asset_class if req.instrument else None
            ),
        )
        if p is None:
            raise AcquireError(
                "no usable provider for request",
                code="PROVIDER_NOT_FOUND",
                context={
                    "category": req.category.value,
                    "asset_class": (
                        req.instrument.asset_class.value
                        if req.instrument else None
                    ),
                    "candidates": [
                        x.provider_id
                        for x in self._registry.discover(
                            category=req.category
                        )
                    ],
                },
            )
        return p

    @staticmethod
    def _validate_request(req: AcquisitionRequest) -> None:
        if req.category in (
            DataCategory.MARKET_DATA, DataCategory.FUNDAMENTALS,
            DataCategory.FILINGS, DataCategory.SHARIAH,
        ) and req.instrument is None:
            raise RequestValidationError(
                "request requires an instrument",
                context={"category": req.category.value},
            )
        if req.category is DataCategory.MACRO and not str(
            req.query.get("indicator") or ""
        ).strip():
            raise RequestValidationError(
                "macro request requires query.indicator",
                context={"category": req.category.value},
            )
        if req.start and req.end and req.start > req.end:
            raise RequestValidationError(
                "start after end",
                context={"start": req.start, "end": req.end},
            )

    def _call_provider(
        self, provider: DataProvider, req: AcquisitionRequest
    ) -> ProviderResult:
        cat = req.category
        if cat is DataCategory.MARKET_DATA:
            if req.query.get("kind") == "quote" or (
                not req.start and not req.end
            ):
                return provider.get_quotes([req.instrument])
            if req.query.get("kind") == "close":
                return provider.get_close_series(
                    req.instrument, start=req.start, end=req.end
                )
            return provider.get_ohlcv(
                req.instrument, start=req.start, end=req.end,
                interval=req.interval,
            )
        if cat is DataCategory.FUNDAMENTALS:
            kind = req.query.get("kind", "statements")
            if kind == "profile":
                return provider.get_company_profile(req.instrument)
            return provider.get_financial_statements(req.instrument)
        if cat is DataCategory.NEWS:
            return provider.get_news(req.query)
        if cat is DataCategory.MACRO:
            return provider.get_macro_series(
                str(req.query.get("indicator", "")),
                geography=str(req.query.get("geography", "")),
                start=req.start, end=req.end,
            )
        if cat is DataCategory.CALENDAR:
            return provider.get_economic_calendar(
                start=req.start, end=req.end,
                geography=str(req.query.get("geography", "")),
            )
        if cat is DataCategory.FILINGS:
            return provider.get_filings(req.instrument)
        if cat is DataCategory.SHARIAH:
            return provider.get_shariah_inputs(req.instrument)
        raise RequestValidationError(
            "unsupported category",
            context={"category": cat.value},
        )

    def _process_records(
        self,
        req: AcquisitionRequest,
        result: ProviderResult,
        outcome: RequestOutcome,
        correlation_id: str,
    ) -> None:
        source = result.source
        normalized: list[dict[str, Any]] = []
        reports: list[NormalizationReport] = []

        for raw in result.records:
            rec, nreport = self._normalize_one(req, raw, source)
            reports.append(nreport)
            if not nreport.ok:
                continue
            normalized.append(rec)

        if not normalized and result.records:
            raise AcquireError(
                "all records failed normalization",
                code="NORMALIZATION_FAILED",
                context={
                    "provider_id": source.provider_id,
                    "total": len(result.records),
                    "errors": [
                        e for r in reports for e in r.errors
                    ][:5],
                },
            )

        # quality + dedup + conflict + store + provenance
        fkey = self._freshness_key(req)
        prior_success = (
            self._freshness.state(fkey).last_success_at is not None
        )
        prev_values: list[Any] = []
        for rec in normalized:
            qreport = self._quality.assess(
                rec,
                category=req.category,
                required_fields=_required_fields(req.category),
                # only judge freshness when we have fetched before;
                # a first-ever fetch of current data is not STALE
                freshness_key=fkey if prior_success else None,
                previous_values=prev_values,
                duplicate_key=_record_key(req, rec),
            )
            rec["quality"] = qreport.status.value
            outcome.quality = qreport.status.value
            self._monitor.record_quality(qreport.status.value)
            if qreport.status in (
                QualityStatus.STALE, QualityStatus.PARTIALLY_VALIDATED,
                QualityStatus.INCOMPLETE,
            ):
                self._emit(EVT_QUALITY_WARNING, {
                    "correlation_id": correlation_id,
                    "category": req.category.value,
                    "status": qreport.status.value,
                    "issues": qreport.issues[:3],
                })
            val = rec.get("close") or rec.get("price") or rec.get("value")
            if val is not None:
                prev_values.append(val)

            key = _record_key(req, rec)
            written = self._persist(req, rec, key, source,
                                    qreport.status)
            if written:
                outcome.stored += 1
            else:
                outcome.duplicates += 1

            if self._provenance is not None:
                try:
                    pv = self._provenance.attach(
                        category=req.category,
                        record_key=key,
                        payload={k: v for k, v in rec.items()
                                 if k != "raw"},
                        source=source,
                        quality=qreport.status,
                        instrument_id=(
                            req.instrument.instrument_id
                            if req.instrument else ""
                        ),
                    )
                    outcome.provenance.append(pv)
                except Exception:  # noqa: BLE001 - provenance must not
                    # destroy acquired data already stored
                    pass

        outcome.records = normalized
        self._maybe_conflict_check(req, normalized, correlation_id)

    def _normalize_one(
        self,
        req: AcquisitionRequest,
        raw: RawRecord,
        source: SourceMeta,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        payload = dict(raw.payload)
        # provider-specific field shapes -> canonical request shapes
        if req.category is DataCategory.MARKET_DATA:
            kind = req.query.get("kind")
            canonical = _canonicalize_market(payload, kind, req)
            if kind == "quote" or (kind is None and not req.start):
                return self._norm.normalize_quote(
                    canonical,
                    instrument_id=req.instrument.instrument_id
                    if req.instrument else "",
                    provider_id=source.provider_id,
                )
            if kind == "close" or "rate" in payload or "price" in payload:
                rec, rep = self._norm.normalize_close_point(canonical)
                rec["instrument_id"] = (
                    req.instrument.instrument_id if req.instrument else ""
                )
                rec["provider_id"] = source.provider_id
                return rec, rep
            return self._norm.normalize_ohlcv(
                canonical,
                instrument_id=req.instrument.instrument_id
                if req.instrument else "",
                provider_id=source.provider_id,
                interval=req.interval,
            )
        if req.category is DataCategory.FUNDAMENTALS:
            if req.query.get("kind") == "profile":
                return _normalize_profile(
                    payload, req, source.provider_id
                )
            return self._norm.normalize_statement(
                payload,
                instrument_id=req.instrument.instrument_id
                if req.instrument else "",
                provider_id=source.provider_id,
                line_item_paths=_statement_paths(payload),
                scale=str(payload.get("scale") or "units"),
            )
        if req.category is DataCategory.NEWS:
            # publisher feeds often omit retrieval time / use RFC-822
            payload.setdefault("retrieved_at", source.retrieved_at)
            pub = payload.get("published_at")
            if isinstance(pub, str) and ("," in pub[:6] or pub.endswith("GMT")):
                try:
                    from email.utils import parsedate_to_datetime

                    dt = parsedate_to_datetime(pub)
                    if dt is not None:
                        payload["published_at"] = dt.isoformat()
                except (TypeError, ValueError):
                    pass  # normalize_news reports unparseable honestly
            return self._norm.normalize_news(
                payload, provider_id=source.provider_id
            )
        if req.category is DataCategory.MACRO:
            return self._norm.normalize_observation(
                payload, provider_id=source.provider_id
            )
        if req.category is DataCategory.CALENDAR:
            return _normalize_calendar(payload, source.provider_id)
        if req.category is DataCategory.FILINGS:
            return _normalize_filing(
                payload, req, source.provider_id
            )
        if req.category is DataCategory.SHARIAH:
            return _normalize_shariah(
                payload, req, source.provider_id
            )
        raise RequestValidationError(
            "unsupported category for normalization",
            context={"category": req.category.value},
        )

    def _persist(
        self,
        req: AcquisitionRequest,
        rec: dict[str, Any],
        key: str,
        source: SourceMeta,
        quality: QualityStatus,
    ) -> bool:
        if req.category is DataCategory.MARKET_DATA and (
            "open" in rec and rec.get("open") is not None
        ):
            return self._store.upsert_price(rec)
        written, _ = self._store.save_record(
            category=req.category,
            record_key=key,
            entity_id=(
                req.instrument.instrument_id if req.instrument
                else str(rec.get("series_id") or rec.get("article_id")
                         or key)
            ),
            payload={k: v for k, v in rec.items() if k != "raw"},
            provider_id=source.provider_id,
            source_ref=source.source_ref,
            original_timestamp=source.original_timestamp,
            retrieved_at=source.retrieved_at,
            quality=quality,
        )
        return written

    def _maybe_conflict_check(
        self,
        req: AcquisitionRequest,
        records: Sequence[dict[str, Any]],
        correlation_id: str,
    ) -> None:
        """Cross-source conflict detection for the same instrument slot."""
        if req.category is not DataCategory.MARKET_DATA or not records:
            return
        latest = records[-1]
        val = latest.get("close") or latest.get("price")
        if val is None or not req.instrument:
            return
        # gather competing stored values for same slot from other providers
        try:
            rows = self._store.list_prices(
                instrument_id=req.instrument.instrument_id,
                interval=req.interval,
                start=str(latest.get("ts", ""))[:10],
                end=str(latest.get("ts", ""))[:10],
                limit=20,
            )
        except Exception:  # noqa: BLE001
            return
        observations: list[tuple[str, Any, Mapping[str, Any]]] = []
        seen_origins: dict[str, str] = {}
        for row in rows:
            pid = row.get("provider_id", "")
            close = row.get("close")
            if close is None:
                continue
            from decimal import Decimal

            try:
                dec = Decimal(str(close))
            except Exception:  # noqa: BLE001
                continue
            observations.append((
                pid, dec,
                {"retrieved_at": row.get("created_at", ""),
                 "source_ref": ""},
            ))
            seen_origins[pid] = pid
        if len(observations) < 2:
            return
        report = self._quality.compare_sources(observations)
        if report.get("conflict"):
            self._monitor.record_conflict()
            self._emit(EVT_CONFLICT, {
                "correlation_id": correlation_id,
                "instrument_id": req.instrument.instrument_id,
                "spread": report.get("spread"),
                "values": [
                    {"source": v["source"], "value": v["value"]}
                    for v in report["values"]
                ],
            })

    # -- cache -------------------------------------------------------------
    def _cache_key(self, req: AcquisitionRequest) -> str:
        return f"{req.dedup_key()}"

    def _read_cache(self, req: AcquisitionRequest) -> list[dict] | None:
        if self._cache is None:
            return None
        try:
            hit = self._cache.get(
                self._cache_key(req), namespace="acquisition"
            )
        except Exception:  # noqa: BLE001
            return None
        if isinstance(hit, list):
            return hit
        return None

    def _write_cache(
        self, req: AcquisitionRequest, records: list[dict[str, Any]]
    ) -> None:
        if self._cache is None or not records:
            return
        ttl = _CACHE_TTL.get(req.category)
        try:
            self._cache.put(
                self._cache_key(req),
                _json_safe(records),
                namespace="acquisition",
                ttl_seconds=ttl,
            )
        except Exception:  # noqa: BLE001 - cache is best-effort
            pass

    # -- freshness persistence --------------------------------------------
    def _freshness_key(self, req: AcquisitionRequest) -> str:
        subject = (
            req.instrument.instrument_id if req.instrument
            else "|".join(
                f"{k}={req.query[k]}" for k in sorted(req.query)
            )
            or req.category.value
        )
        return FreshnessTracker.make_key(req.category, subject)

    def _write_freshness(self, key: str) -> None:
        try:
            st = self._freshness.state(key)
            self._store.save_freshness(key, st.as_dict())
        except Exception:  # noqa: BLE001
            pass

    def load_freshness(self) -> None:
        """Restore persisted freshness state after restart."""
        try:
            rows = self._store.load_freshness()
        except Exception:  # noqa: BLE001
            return
        for row in rows:
            key = str(row.get("freshness_key") or "")
            if not key:
                continue
            st = self._freshness.state(key)
            st.last_success_at = row.get("last_success_at")
            st.last_attempt_at = row.get("last_attempt_at")
            st.last_status = str(row.get("last_status") or "")
            st.next_eligible_at = row.get("next_eligible_at")
            st.last_record_ts = row.get("last_record_ts")

    # -- introspection -----------------------------------------------------
    def job_history(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return [
                j.as_dict() for j in reversed(self._jobs[-limit:])
            ]


# ------------------------------------------------------------------ utils --

_CACHE_TTL: dict[DataCategory, int] = {
    DataCategory.MARKET_DATA: 300,
    DataCategory.NEWS: 300,
    DataCategory.MACRO: 3_600,
    DataCategory.CALENDAR: 3_600,
    DataCategory.FUNDAMENTALS: 21_600,
    DataCategory.FILINGS: 3_600,
    DataCategory.SHARIAH: 86_400,
}


def _canonicalize_market(
    payload: dict[str, Any], kind: str | None, req: AcquisitionRequest
) -> dict[str, Any]:
    """Map provider-specific key names to canonical quote/ohlcv fields."""
    out = dict(payload)
    if "date" in out and "ts" not in out:
        out["ts"] = out["date"]
    if "rate" in out:
        out.setdefault("close", out["rate"])
        out.setdefault("price", out["rate"])   # quote path uses price
    if "current_price" in out:
        out.setdefault("price", out["current_price"])
    if "last" in out:
        out.setdefault("price", out["last"])
    if "ts_ms" in out and "ts" not in out:
        out["ts"] = out["ts_ms"]          # epoch ms handled by parser
    if "last_updated" in out and "ts" not in out:
        out["ts"] = out["last_updated"]
    if "time" in out and "ts" not in out:
        out["ts"] = out["time"]
    if kind == "quote" or (kind is None and "price" in out
                           and "open" not in out):
        # coin markets payload: symbol/name present, price current_price
        out.setdefault("currency", out.get("vs_currency") or
                       (req.instrument.quote_currency
                        if req.instrument else "") or "")
        if "currency" in out and not out["currency"]:
            out["currency"] = req.instrument.quote_currency if req.instrument else ""
    return out


def _required_fields(category: DataCategory) -> tuple[str, ...]:
    return {
        DataCategory.MARKET_DATA: ("instrument_id", "ts"),
        DataCategory.NEWS: ("headline", "published_at"),
        DataCategory.MACRO: ("series_id", "period"),
        DataCategory.FUNDAMENTALS: ("period_end", "statement_type"),
        DataCategory.CALENDAR: ("title", "scheduled_at"),
        DataCategory.FILINGS: ("cik", "form_type", "filed_at"),
        DataCategory.SHARIAH: ("instrument_id",),
    }.get(category, ())


def _record_key(req: AcquisitionRequest, rec: Mapping[str, Any]) -> str:
    iid = req.instrument.instrument_id if req.instrument else ""
    if req.category is DataCategory.MARKET_DATA:
        ts = rec.get("ts")
        ts_s = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
        return f"{iid}|{req.interval}|{ts_s}"
    if req.category is DataCategory.NEWS:
        return str(rec.get("article_id") or content_hash(rec)[:16])
    if req.category is DataCategory.MACRO:
        return (
            f"{rec.get('series_id')}|{rec.get('period')}"
        )
    if req.category is DataCategory.FUNDAMENTALS:
        return (
            f"{iid}|{rec.get('statement_type')}"
            f"|{rec.get('period_end')}|{rec.get('filing_id')}"
        )
    if req.category is DataCategory.CALENDAR:
        return str(rec.get("event_id") or content_hash(rec)[:16])
    if req.category is DataCategory.FILINGS:
        return f"{rec.get('cik')}|{rec.get('accession')}"
    if req.category is DataCategory.SHARIAH:
        return f"{iid}|shariah"
    return content_hash(rec)[:24]


def _statement_paths(payload: Mapping[str, Any]) -> dict[str, str]:
    """Line items arrive nested under line_items for most providers."""
    items = payload.get("line_items")
    if isinstance(items, Mapping):
        return {k: f"line_items.{k}" for k in items}
    return {}


def _normalize_profile(
    payload: dict[str, Any], req: AcquisitionRequest, provider_id: str
) -> tuple[dict[str, Any], NormalizationReport]:
    from .normalization import NormalizationReport

    rep = NormalizationReport()
    iid = req.instrument.instrument_id if req.instrument else ""
    if not payload.get("name"):
        rep.fail("profile name missing")
    rec = {
        "instrument_id": iid,
        "name": str(payload.get("name") or ""),
        "cik": str(payload.get("cik") or ""),
        "sector": str(payload.get("sector") or ""),
        "industry": str(payload.get("industry") or ""),
        "country": str(payload.get("country") or ""),
        "currency": str(payload.get("currency") or "").upper(),
        "description": str(payload.get("description") or ""),
        "website": str(payload.get("website") or ""),
        "provider_id": provider_id,
        "business_activities": tuple(
            payload.get("business_activities") or ()
        ),
        "revenue_segments": dict(payload.get("revenue_segments") or {}),
    }
    return rec, rep


def _normalize_calendar(
    payload: dict[str, Any], provider_id: str
) -> tuple[dict[str, Any], NormalizationReport]:
    from .normalization import NormalizationReport, to_timestamp

    rep = NormalizationReport()
    title = str(payload.get("title") or "").strip()
    if not title:
        rep.fail("calendar title missing")
    sched = to_timestamp(
        payload.get("scheduled_at"), field_name="scheduled_at",
        required=True,
    )
    rec = {
        "event_id": str(payload.get("event_id") or content_hash(payload)[:16]),
        "title": title,
        "scheduled_at": sched,
        "category": str(payload.get("category") or ""),
        "geography": str(payload.get("geography") or ""),
        "importance": str(payload.get("importance") or ""),
        "provider_id": provider_id,
    }
    return rec, rep


def _normalize_filing(
    payload: dict[str, Any], req: AcquisitionRequest,
    provider_id: str,
) -> tuple[dict[str, Any], NormalizationReport]:
    from .normalization import NormalizationReport, to_timestamp

    rep = NormalizationReport()
    cik = str(payload.get("cik") or "")
    form = str(payload.get("form_type") or "")
    if not cik or not form:
        rep.fail("filing requires cik and form_type")
    filed = to_timestamp(
        payload.get("filed_at"), field_name="filed_at", required=True
    )
    rec = {
        "cik": cik,
        "form_type": form,
        "accession": str(payload.get("accession") or ""),
        "filed_at": filed,
        "title": str(payload.get("title") or ""),
        "url": str(payload.get("url") or ""),
        "document_url": str(payload.get("document_url") or ""),
        "provider_id": provider_id,
        "instrument_id": (
            req.instrument.instrument_id if req.instrument else ""
        ),
    }
    return rec, rep


def _normalize_shariah(
    payload: dict[str, Any], req: AcquisitionRequest,
    provider_id: str,
) -> tuple[dict[str, Any], NormalizationReport]:
    from .normalization import NormalizationReport, to_decimal

    rep = NormalizationReport()
    iid = req.instrument.instrument_id if req.instrument else ""
    rec: dict[str, Any] = {
        "instrument_id": iid,
        "provider_id": provider_id,
        "total_debt": to_decimal(
            payload.get("total_debt"), field_name="total_debt"
        ),
        "cash_and_equivalents": to_decimal(
            payload.get("cash_and_equivalents"),
            field_name="cash_and_equivalents",
        ),
        "total_assets": to_decimal(
            payload.get("total_assets"), field_name="total_assets"
        ),
        "business_activities": tuple(
            payload.get("business_activities") or ()
        ),
        "revenue_segments": dict(payload.get("revenue_segments") or {}),
        "note": "inputs only; screening methodology not applied",
    }
    return rec, rep


def _json_safe(obj: Any) -> Any:
    from .store import dumps
    import json

    if isinstance(obj, (dict, list, tuple)):
        return json.loads(dumps(obj if not isinstance(obj, tuple)
                                else list(obj)))
    return obj


__all__ = [
    "AcquisitionRequest",
    "RequestOutcome",
    "JobReport",
    "AcquisitionEngine",
    "EVT_STARTED", "EVT_COMPLETED", "EVT_PARTIAL", "EVT_FAILED",
    "EVT_PROVIDER_STATUS", "EVT_DATA_UPDATED", "EVT_QUALITY_WARNING",
    "EVT_CONFLICT", "EVT_BECAME_STALE",
]
