"""EvidenceTruthModule — Phase 1.5 CoreEngine integration.

Registers the ``evidence.*`` service family on the shared engine,
reads module-scoped config, publishes versioned ``evidence.*`` /
``claim.*`` / ``conflict.*`` / ``source.*`` events **after** durable
persistence, and reports honest health through the core rollup.

Wiring rules:

* persistence comes exclusively from ``data.infrastructure``
  (``data.repository`` + ``data.provenance``) — no second database;
* AI (``ai.inference``) is optional — deterministic verification
  never depends on it;
* event publication failures are isolated: committed data is never
  rolled back by a subscriber error.
"""

from __future__ import annotations

import time
from dataclasses import replace as dc_replace
from typing import Any, Mapping

from omar_core import (
    DependencyKind,
    DependencySpec,
    HealthStatus,
    ModuleContext,
    ModuleHealth,
    ModuleMetadata,
    ServiceLifetime,
)
from omar_core.module import Module

from .ai_bridge import AiEvidenceBridge
from .audit import EvidenceAuditService
from .claims import ClaimRegistry
from .confidence import ConfidenceAssessmentService
from .conflicts import ConflictDetector, ConflictResolver
from .domain import default_validators
from .errors import EvidenceDependencyError, EvidenceError
from .evidence import EvidenceRegistry
from .graph import EvidenceGraph
from .monitor import EvidenceMonitor
from .policy import (
    ConfidencePolicy,
    EvidencePolicy,
    EvidencePolicyRegistry,
    VerificationPolicy,
)
from .sources import (
    SourceDependencyService,
    SourceRegistry,
    SourceReliabilityService,
)
from .store import EvidenceStore
from .temporal import TemporalEvidenceService
from .types import ClaimCategory, DerivationMethod, EvidenceType
from .verification import ClaimVerifier

SERVICE_IDS = (
    "evidence.registry",
    "evidence.repository",
    "claims.registry",
    "claims.verifier",
    "sources.registry",
    "sources.reliability",
    "sources.dependencies",
    "conflicts.detector",
    "conflicts.resolver",
    "evidence.graph",
    "evidence.temporal",
    "evidence.confidence",
    "evidence.policy",
    "evidence.audit",
    "evidence.monitor",
)


class EvidenceTruthModule(Module):
    """Owns the evidence & truth layer for one engine."""

    metadata = ModuleMetadata(
        id="evidence.truth",
        name="Evidence & Truth Infrastructure",
        version="1.5.0",
        api_version=">=1.0,<2.0",
        description=(
            "Traceable, verifiable, time-aware evidence and claims: "
            "source intelligence, deterministic verification, "
            "conflicts, temporal reconstruction and the evidence "
            "graph — built on omar_data persistence."
        ),
        dependencies=(
            DependencySpec(
                name="events",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="publishes evidence.*/claim.*/conflict.* events",
            ),
            DependencySpec(
                name="config",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="module-scoped settings with safe defaults",
            ),
            DependencySpec(
                name="data.infrastructure",
                kind=DependencyKind.MODULE,
                required=True,
                reason="all persistence via data.repository / "
                       "data.provenance (no second store)",
            ),
            DependencySpec(
                name="ai.inference",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="optional claim extraction & explanations — "
                       "deterministic verification never needs it",
            ),
        ),
        capabilities=(
            "evidence.record:register",
            "claims.verify:run",
            "sources.reliability:evaluate",
            "conflicts.detect:run",
            "evidence.graph:traverse",
            "evidence.temporal:query",
        ),
        tags=("evidence", "claims", "truth", "phase-1.5"),
    )

    def __init__(self) -> None:
        self._context: ModuleContext | None = None
        self._init_error: str | None = None
        self._initialized = False
        self._store: EvidenceStore | None = None
        self._policies: EvidencePolicyRegistry | None = None
        self._monitor: EvidenceMonitor | None = None
        self._evidence: EvidenceRegistry | None = None
        self._claims: ClaimRegistry | None = None
        self._sources: SourceRegistry | None = None
        self._reliability: SourceReliabilityService | None = None
        self._dependencies: SourceDependencyService | None = None
        self._detector: ConflictDetector | None = None
        self._resolver: ConflictResolver | None = None
        self._confidence: ConfidenceAssessmentService | None = None
        self._graph: EvidenceGraph | None = None
        self._temporal: TemporalEvidenceService | None = None
        self._verifier: ClaimVerifier | None = None
        self._bridge: AiEvidenceBridge | None = None
        self._audit: EvidenceAuditService | None = None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def initialize(self, context: ModuleContext) -> None:
        self._context = context
        self._init_error = None
        try:
            self._build()
            self._initialized = True
        except Exception as exc:  # noqa: BLE001 - surfaced via health
            self._initialized = False
            self._init_error = f"{type(exc).__name__}: {exc}"
            raise

    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        """Publish an event; failures never touch committed data.

        Mirror counters are updated here so observability reflects the
        events actually emitted (post-persistence).
        """
        if self._monitor is not None:
            try:
                if topic == "conflict.detected":
                    self._monitor.record_conflict(
                        state=str(payload.get("state", "open")))
                elif topic in ("conflict.resolved",
                               "conflict.explained"):
                    self._monitor.record_conflict(
                        state=str(payload.get("state", "")))
                elif topic == "evidence.recorded":
                    self._monitor.incr("events.evidence_recorded")
                elif topic in ("claim.verified", "claim.status_changed",
                               "claim.assessed"):
                    self._monitor.incr(f"event.{topic}")
            except Exception:  # noqa: BLE001 - counters are best-effort
                pass
        if self._context is None:
            return
        try:
            self._context.emit(topic, dict(payload))
        except Exception:  # noqa: BLE001 - isolation boundary
            if self._monitor is not None:
                self._monitor.record_event_failure(topic)

    def _build(self) -> None:
        assert self._context is not None
        ctx = self._context
        cfg = dict(ctx.config or {})

        # -- persistence (omar_data only) --------------------------------
        try:
            repos = ctx.resolve("data.repository")
        except Exception as exc:
            raise EvidenceDependencyError(
                "data.repository unavailable — register "
                "DataInfrastructureModule before EvidenceTruthModule"
            ) from exc
        namespace = str(cfg.get("namespace", "evidence"))
        self._store = EvidenceStore(repos, namespace=namespace)
        self._store.ensure_schemas()

        # -- policies (config overrides on documented defaults) ----------
        self._policies = self._build_policies(cfg)
        self._policies.persist_defaults(self._store)

        # -- shared bits --------------------------------------------------
        self._monitor = EvidenceMonitor()
        clock_ms = time.monotonic

        def _emit(topic: str, payload: Mapping[str, Any]) -> None:
            self._emit(topic, payload)

        self._sources = SourceRegistry(self._store, emit=_emit)
        self._reliability = SourceReliabilityService(
            self._sources, self._store, emit=_emit)
        self._dependencies = SourceDependencyService(
            self._sources, self._store, emit=_emit)
        self._evidence = EvidenceRegistry(
            self._store, policies=self._policies, emit=_emit)
        self._claims = ClaimRegistry(self._store, emit=_emit)
        self._detector = ConflictDetector(
            self._store, validators=default_validators(), emit=_emit)
        self._resolver = ConflictResolver(self._store, emit=_emit)
        self._confidence = ConfidenceAssessmentService(self._policies)
        self._graph = EvidenceGraph(
            self._store, policies=self._policies, emit=_emit)
        self._temporal = TemporalEvidenceService(
            self._store, self._evidence)
        self._verifier = ClaimVerifier(
            self._store, self._evidence, self._claims, self._sources,
            self._reliability, self._dependencies, self._detector,
            self._confidence, self._policies,
            validators=default_validators(),
            graph=self._graph, emit=_emit)
        self._temporal.bind_verifier(self._verifier)

        # -- audit (reuses omar_data provenance) -------------------------
        provenance = ctx.try_resolve("data.provenance")
        self._audit = EvidenceAuditService(provenance)

        # -- optional AI bridge ------------------------------------------
        self._bridge = AiEvidenceBridge(
            self._claims, emit=_emit)
        ai_cfg = cfg.get("ai") or {}
        if ai_cfg.get("enabled") and ctx.has_service("ai.inference"):
            try:
                inference = ctx.resolve("ai.inference")
                self._bridge.bind(
                    lambda prompt: _ai_invoke(inference, prompt),
                    provider_id=str(ai_cfg.get("provider_id", "")),
                    model_id=str(ai_cfg.get("model_id", "")),
                    prompt_version=str(
                        ai_cfg.get("prompt_version", "extract-v1")),
                )
            except Exception:  # noqa: BLE001 - AI stays optional
                pass

        _ = clock_ms
        self._register_services()

    @staticmethod
    def _build_policies(cfg: Mapping[str, Any]) -> EvidencePolicyRegistry:
        registry = EvidencePolicyRegistry()
        pcfg = cfg.get("policy") or {}
        conf = pcfg.get("confidence")
        if isinstance(conf, Mapping):
            base = registry.confidence()
            kwargs: dict[str, Any] = {}
            if "weights" in conf and isinstance(conf["weights"], Mapping):
                kwargs["weights"] = dict(conf["weights"])
            if "min_dimensions" in conf:
                kwargs["min_dimensions"] = int(conf["min_dimensions"])
            if kwargs:
                registry.register_confidence(dc_replace(base, **kwargs))
        ver = pcfg.get("verification")
        if isinstance(ver, Mapping):
            base = registry.verification()
            kwargs = {}
            for key in ("stale_after_days", "min_support_supported",
                        "min_support_strong", "value_tolerance"):
                if key in ver:
                    kwargs[key] = type(getattr(base, key))(ver[key])
            for key in ("verified_requires_authoritative",
                        "verified_requires_independence",
                        "verified_never_from_model_only",
                        "expire_evidence", "partial_on_scope_gap"):
                if key in ver:
                    kwargs[key] = bool(ver[key])
            if kwargs:
                registry.register_verification(dc_replace(base, **kwargs))
        ev = pcfg.get("evidence")
        if isinstance(ev, Mapping):
            base = registry.evidence()
            kwargs = {}
            for key in ("max_payload_bytes", "max_evidence_per_claim",
                        "max_graph_depth", "max_graph_nodes",
                        "max_report_chars", "max_text_chars"):
                if key in ev:
                    kwargs[key] = int(ev[key])
            if kwargs:
                registry.register_evidence(dc_replace(base, **kwargs))
        return registry

    def _register_services(self) -> None:
        assert self._context is not None
        ctx = self._context
        pairs = (
            ("evidence.registry", self._evidence, EvidenceRegistry,
             "evidence records: record/revise/integrity"),
            ("evidence.repository", self._store, EvidenceStore,
             "typed persistence over omar_data repositories"),
            ("claims.registry", self._claims, ClaimRegistry,
             "structured claims + status transitions"),
            ("claims.verifier", self._verifier, ClaimVerifier,
             "deterministic 18-step verification pipeline"),
            ("sources.registry", self._sources, SourceRegistry,
             "source identity profiles"),
            ("sources.reliability", self._reliability,
             SourceReliabilityService,
             "ten-dimension transparent reliability"),
            ("sources.dependencies", self._dependencies,
             SourceDependencyService,
             "shared-upstream mapping + independence"),
            ("conflicts.detector", self._detector, ConflictDetector,
             "comparability-first contradiction detection"),
            ("conflicts.resolver", self._resolver, ConflictResolver,
             "conflict lifecycle with preserved history"),
            ("evidence.graph", self._graph, EvidenceGraph,
             "bounded persistent relationship graph"),
            ("evidence.temporal", self._temporal,
             TemporalEvidenceService,
             "as-of queries, snapshots, revision chains"),
            ("evidence.confidence", self._confidence,
             ConfidenceAssessmentService,
             "explainable dimension-based confidence"),
            ("evidence.policy", self._policies, EvidencePolicyRegistry,
             "versioned verification/confidence policies"),
            ("evidence.audit", self._audit, EvidenceAuditService,
             "audit via data.provenance (evidence namespace)"),
            ("evidence.monitor", self._monitor, EvidenceMonitor,
             "bounded counters and verification history"),
        )
        for name, instance, interface, purpose in pairs:
            if instance is None:
                continue
            ctx.register(
                name,
                lambda inst=instance: inst,
                lifetime=ServiceLifetime.SINGLETON,
                interface=interface,
                metadata={"purpose": purpose},
            )

    def activate(self) -> None:
        self._emit("evidence.module.activated", {
            "module": self.metadata.id,
            "version": self.metadata.version,
        })

    def suspend(self, reason: str) -> None:
        self._emit("evidence.module.suspended", {"reason": reason})

    def resume(self) -> None:
        self._emit("evidence.module.resumed", {})

    def shutdown(self, reason: str) -> None:
        self._emit("evidence.module.stopped", {"reason": reason})
        self._initialized = False

    # ------------------------------------------------------------------
    # health
    # ------------------------------------------------------------------
    def health(self) -> ModuleHealth:
        if not self._initialized or self._store is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False},
            )
        try:
            counts = self._store.counts()
            open_conflicts = len(self._store.list_conflicts(
                state="open", limit=500))
            details = {
                "evidence_records": counts.get("evidence_records", 0),
                "claims": counts.get("evidence_claims", 0),
                "sources": counts.get("evidence_sources", 0),
                "edges": counts.get("evidence_edges", 0),
                "assessments": counts.get("evidence_assessments", 0),
                "open_conflicts": open_conflicts,
                "policies": (self._policies.snapshot()["active"]
                             if self._policies else {}),
                "audit_available": bool(
                    self._audit and self._audit.available),
                "ai_available": bool(
                    self._bridge and self._bridge.available),
                "services": list(SERVICE_IDS),
            }
            return ModuleHealth(
                status=HealthStatus.OK,
                message=f"{details['evidence_records']} evidence / "
                        f"{details['claims']} claims / "
                        f"{open_conflicts} open conflicts",
                details=details,
            )
        except Exception as exc:  # noqa: BLE001 - health never raises
            return ModuleHealth(
                status=HealthStatus.DEGRADED,
                message=f"health inspection failed: {type(exc).__name__}",
                details={"error": str(exc)[:200]},
            )

    # ------------------------------------------------------------------
    # convenience API (used by examples and integration tests)
    # ------------------------------------------------------------------
    @property
    def evidence(self) -> EvidenceRegistry:
        if self._evidence is None:
            raise EvidenceDependencyError("module not initialized")
        return self._evidence

    @property
    def claims(self) -> ClaimRegistry:
        if self._claims is None:
            raise EvidenceDependencyError("module not initialized")
        return self._claims

    @property
    def verifier(self) -> ClaimVerifier:
        if self._verifier is None:
            raise EvidenceDependencyError("module not initialized")
        return self._verifier

    @property
    def sources(self) -> SourceRegistry:
        if self._sources is None:
            raise EvidenceDependencyError("module not initialized")
        return self._sources

    @property
    def reliability(self) -> SourceReliabilityService:
        if self._reliability is None:
            raise EvidenceDependencyError("module not initialized")
        return self._reliability

    @property
    def dependencies(self) -> SourceDependencyService:
        if self._dependencies is None:
            raise EvidenceDependencyError("module not initialized")
        return self._dependencies

    @property
    def graph(self) -> EvidenceGraph:
        if self._graph is None:
            raise EvidenceDependencyError("module not initialized")
        return self._graph

    @property
    def temporal(self) -> TemporalEvidenceService:
        if self._temporal is None:
            raise EvidenceDependencyError("module not initialized")
        return self._temporal

    @property
    def conflicts(self) -> ConflictDetector:
        if self._detector is None:
            raise EvidenceDependencyError("module not initialized")
        return self._detector

    @property
    def resolver(self) -> ConflictResolver:
        if self._resolver is None:
            raise EvidenceDependencyError("module not initialized")
        return self._resolver

    @property
    def monitor(self) -> EvidenceMonitor:
        if self._monitor is None:
            raise EvidenceDependencyError("module not initialized")
        return self._monitor

    @property
    def bridge(self) -> AiEvidenceBridge:
        if self._bridge is None:
            raise EvidenceDependencyError("module not initialized")
        return self._bridge

    @property
    def policies(self) -> EvidencePolicyRegistry:
        if self._policies is None:
            raise EvidenceDependencyError("module not initialized")
        return self._policies

    def record_evidence(self, **kwargs: Any):
        """Module-level sugar → EvidenceRegistry.record."""
        started = time.monotonic()
        record, written = self.evidence.record(**kwargs)
        if self._monitor:
            if written:
                self._monitor.record_evidence(
                    evidence_id=record.evidence_id,
                    origin=record.origin)
            self._monitor.incr("record_calls")
        _ = started
        if written and self._audit and self._audit.available:
            self._audit.record(
                "evidence.recorded",
                entity_type="evidence",
                entity_id=record.evidence_id,
                details={"source_id": record.source_id,
                         "type": record.evidence_type.value})
        return record, written

    def verify_claim(self, claim: Any, **kwargs: Any):
        """Module-level sugar → ClaimVerifier.verify with metrics."""
        started = time.monotonic()
        assessment = self.verifier.verify(claim, **kwargs)
        elapsed_ms = (time.monotonic() - started) * 1000.0
        if self._monitor:
            self._monitor.record_verification(
                claim_id=assessment.claim_id,
                status=assessment.status.value,
                duration_ms=elapsed_ms)
        if self._audit and self._audit.available:
            self._audit.record(
                "claim.assessed",
                entity_type="claim",
                entity_id=assessment.claim_id,
                details={"status": assessment.status.value,
                         "assessment_id": assessment.assessment_id},
                correlation_id=assessment.correlation_id or "")
        return assessment

    def status_report(self) -> dict[str, Any]:
        """Honest dashboard: counts + statuses, no live claims."""
        counts = self._store.counts() if self._store else {}
        claims_by_status: dict[str, int] = {}
        if self._store:
            for claim in self._store.list_claims(limit=500):
                key = claim.verification_status.value
                claims_by_status[key] = claims_by_status.get(key, 0) + 1
        return {
            "module": self.metadata.id,
            "version": self.metadata.version,
            "counts": counts,
            "claims_by_status": claims_by_status,
            "open_conflicts": len(self._store.list_conflicts(
                state="open")) if self._store else 0,
            "monitor": (self._monitor.snapshot()
                        if self._monitor else {}),
            "policies": self._policies.snapshot()["active"]
            if self._policies else {},
            "ai_available": bool(self._bridge and self._bridge.available),
            "audit_available": bool(self._audit and self._audit.available),
        }


def _ai_invoke(inference: Any, prompt: str) -> str:
    """Defensive adapter over the optional ai.inference service."""
    request = None
    try:
        from omar_ai import ChatRequest  # type: ignore
        request = ChatRequest.of(prompt)
    except Exception:  # noqa: BLE001 - fall back to plain string
        request = prompt
    result = inference.complete(request)
    for attr in ("text", "content", "output", "message", "response"):
        value = getattr(result, attr, None)
        if isinstance(value, str) and value:
            return value
    if isinstance(result, Mapping):
        for key in ("text", "content", "output", "message"):
            value = result.get(key)
            if isinstance(value, str) and value:
                return value
    raise EvidenceError(
        "ai.inference response has no textual output field")
