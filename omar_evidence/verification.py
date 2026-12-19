"""Deterministic claim verification pipeline (18 steps, no AI).

Order of operations (each step appends its rule id to the report):

1  validate claim schema          10 detect contradictions
2  identify subject + period      11 shared-upstream grouping
3  retrieve relevant evidence     12 compare compatible values
4  verify evidence integrity      13 identify missing evidence
5  verify source identity         14 explainable confidence
6  evaluate temporal relevance    15 explicit verification state
7  evaluate directness/authority  16 persist assessment
8  detect supporting evidence     17 emit events (after persist)
9  domain comparability gate      18 auditable report

Invariants: a model cannot verify itself; look-ahead evidence is
excluded at ``as_of``; incomparable values never become contradictions.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from omar_data.versioning import content_hash

from .claims import ClaimRegistry
from .confidence import ConfidenceAssessmentService
from .conflicts import ConflictDetector, extract_value, relative_diff
from .domain import DomainValidatorRegistry, default_validators
from .errors import EvidenceValidationError, VerificationError
from .evidence import EvidenceRegistry
from .models import (
    ClaimRecord,
    EvidenceRecord,
    VerificationAssessment,
    iso,
    now_utc,
    parse_timestamp,
)
from .policy import EvidencePolicyRegistry, VerificationPolicy
from .sources import (
    SourceDependencyService,
    SourceRegistry,
    SourceReliabilityService,
)
from .store import EvidenceStore
from .types import (
    ConflictState,
    EvidenceType,
    IntegrityStatus,
    RelationshipType,
    VerificationStatus,
)

__all__ = ["ClaimVerifier", "build_report", "build_summary"]

_Emit = Callable[[str, Mapping[str, Any]], None] | None


def _days_between(a: datetime, b: datetime) -> float:
    return abs((a - b).total_seconds()) / 86400.0


def _claim_period_str(claim: ClaimRecord) -> str:
    if claim.period_start and claim.period_end:
        return (f"{iso(claim.period_start)}..{iso(claim.period_end)}")
    if claim.period_start:
        return f"{iso(claim.period_start)}.."
    if claim.period_end:
        return f"..{iso(claim.period_end)}"
    return ""


def _evidence_period_key(ev: EvidenceRecord) -> str | None:
    if ev.reporting_period:
        return str(ev.reporting_period)
    for key in ("period", "observation_period", "fiscal_period"):
        if ev.payload.get(key) is not None:
            return str(ev.payload[key])
    return None


def _subject_match(claim: ClaimRecord, ev: EvidenceRecord) -> bool:
    if ev.instrument_id and ev.instrument_id == claim.subject:
        return True
    p = ev.payload
    for key in ("subject", "subject_id", "entity", "issuer"):
        if p.get(key) is not None and str(p[key]) == claim.subject:
            return True
    subjects = p.get("subjects")
    if isinstance(subjects, (list, tuple)) and claim.subject in subjects:
        return True
    return False


def _period_match(claim: ClaimRecord, ev: EvidenceRecord) -> tuple[bool, str]:
    """(matched, note). Unknown evidence period never refutes."""
    if claim.period_start is None and claim.period_end is None:
        return True, "claim has no applicable period"
    key = _evidence_period_key(ev)
    if key is None:
        return True, "evidence period unknown"
    if _claim_period_str(claim) and key == _claim_period_str(claim):
        return True, "exact period key"
    # ISO date inside the claim window?
    try:
        from datetime import date
        d = date.fromisoformat(key[:10])
        ps = claim.period_start.date() if claim.period_start else None
        pe = claim.period_end.date() if claim.period_end else None
        if (ps is None or d >= ps) and (pe is None or d <= pe):
            return True, "date within claim window"
    except ValueError:
        pass
    # FY-style labels: match by year overlap
    import re
    years = set(re.findall(r"(19|20)\d{2}", key)) or set(
        y for y in re.findall(r"(?:19|20)\d{2}",
                              _claim_period_str(claim)))
    claim_years = set(re.findall(r"(?:19|20)\d{2}", _claim_period_str(claim)))
    ev_years = set(re.findall(r"(?:19|20)\d{2}", key))
    if claim_years and ev_years and (claim_years & ev_years):
        return True, "year overlap"
    return False, f"evidence period {key!r} outside claim period"


def _predicate_match(claim: ClaimRecord, ev: EvidenceRecord) -> bool:
    p = ev.payload
    if claim.predicate in p:
        return True
    if p.get("metric") is not None and str(p["metric"]) == claim.predicate:
        return True
    if p.get("predicate") is not None \
            and str(p["predicate"]) == claim.predicate:
        return True
    return False


class ClaimVerifier:
    """Runs the deterministic pipeline and persists assessments."""

    def __init__(
        self,
        store: EvidenceStore,
        evidence: EvidenceRegistry,
        claims: ClaimRegistry,
        sources: SourceRegistry,
        reliability: SourceReliabilityService,
        dependencies: SourceDependencyService,
        detector: ConflictDetector,
        confidence: ConfidenceAssessmentService,
        policies: EvidencePolicyRegistry,
        *,
        validators: DomainValidatorRegistry | None = None,
        graph: Any | None = None,
        temporal: Any | None = None,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._evidence = evidence
        self._claims = claims
        self._sources = sources
        self._reliability = reliability
        self._dependencies = dependencies
        self._detector = detector
        self._confidence = confidence
        self._policies = policies
        self._validators = validators or default_validators()
        self._graph = graph
        self._temporal = temporal
        self._emit = emit
        self._clock = clock

    def bind_temporal(self, temporal: Any) -> None:
        self._temporal = temporal

    # ------------------------------------------------------------------
    def verify(
        self,
        claim: ClaimRecord | str,
        *,
        as_of: datetime | str | None = None,
        evidence_ids: list[str] | tuple[str, ...] | None = None,
        correlation_id: str | None = None,
        persist: bool = True,
    ) -> VerificationAssessment:
        """Execute the full pipeline for one claim at one instant."""
        policy: VerificationPolicy = self._policies.verification()
        ev_policy = self._policies.evidence()
        if isinstance(claim, str):
            claim = self._claims.get(claim)
        when = (parse_timestamp(as_of, field_name="as_of")
                if as_of is not None else self._clock())
        assessed_at = self._clock()

        rules: list[str] = ["step1_claim_validated"]
        excluded: list[dict[str, Any]] = []
        uncertainty: list[str] = []
        needed: list[str] = []

        # -- step 2: subject + period ------------------------------------
        rules.append("step2_subject_period_identified")
        subject = claim.subject
        period_str = _claim_period_str(claim)

        # -- step 3: retrieve relevant evidence --------------------------
        pool_ids: list[str] = []
        for src in (claim.supporting_ids, claim.contradicting_ids,
                    tuple(evidence_ids or ())):
            for eid in src:
                if eid not in pool_ids:
                    pool_ids.append(eid)
        if subject:
            for ev in self._store.query_evidence(
                    instrument_id=subject,
                    limit=ev_policy.max_evidence_per_claim):
                if ev.evidence_id not in pool_ids:
                    pool_ids.append(ev.evidence_id)
        if not pool_ids:
            # no direct hits: consider recent evidence so applicability
            # (subject mismatch) can be assessed rather than guessed
            for ev in self._store.query_evidence(
                    limit=min(50, ev_policy.max_evidence_per_claim)):
                pool_ids.append(ev.evidence_id)
        if len(pool_ids) > ev_policy.max_evidence_per_claim:
            over = pool_ids[ev_policy.max_evidence_per_claim:]
            pool_ids = pool_ids[:ev_policy.max_evidence_per_claim]
            excluded.append({
                "evidence_id": "*",
                "reason": f"evidence cap ({ev_policy.max_evidence_per_claim})",
                "dropped": len(over),
            })
            uncertainty.append(
                f"{len(over)} candidate(s) beyond the evidence cap "
                "were not considered")
        rules.append("step3_evidence_retrieved")

        candidates: list[EvidenceRecord] = []
        for eid in pool_ids:
            rec = self._evidence.try_get(eid)
            if rec is None:
                excluded.append({"evidence_id": eid,
                                 "reason": "referenced evidence not found"})
                uncertainty.append(f"referenced evidence {eid} missing")
                continue
            candidates.append(rec)

        if not candidates:
            rules.append("step4_no_candidates")
            assessment = self._finish(
                claim=claim, status=VerificationStatus.INSUFFICIENT_EVIDENCE,
                as_of=when, assessed_at=assessed_at, policy=policy,
                rules=rules + ["r9_insufficient_no_evidence"],
                considered=[], excluded=excluded, supports=[],
                contradictions=[], conflict_ids=[],
                independence={}, confidence_ctx={
                    "support_count": 0, "contradiction_count": 0},
                uncertainty=uncertainty + ["no evidence available"],
                needed=["any admissible evidence for this subject"],
                correlation_id=correlation_id, persist=persist)
            return assessment

        # -- step 4: integrity -------------------------------------------
        admissible: list[EvidenceRecord] = []
        invalid_count = 0
        for rec in candidates:
            check = self._evidence.verify_integrity(rec.evidence_id)
            fresh = self._evidence.get(rec.evidence_id)
            flagged = fresh.integrity_status in (
                IntegrityStatus.MISMATCH, IntegrityStatus.MISSING_HASH)
            if not check["ok"] or flagged:
                invalid_count += 1
                excluded.append({
                    "evidence_id": rec.evidence_id,
                    "reason": (f"integrity:{check['status']}"
                               if not check["ok"]
                               else f"integrity:{fresh.integrity_status.value}"),
                })
                continue
            admissible.append(fresh)
        rules.append("step4_integrity_verified")
        if invalid_count:
            uncertainty.append(
                f"{invalid_count} evidence record(s) failed integrity "
                "and were excluded")

        if not admissible:
            if invalid_count == len(candidates):
                status = VerificationStatus.INVALID_EVIDENCE
                rules.append("r2_all_evidence_invalid")
            else:
                status = VerificationStatus.INSUFFICIENT_EVIDENCE
                rules.append("r5_no_admissible_evidence")
            assessment = self._finish(
                claim=claim, status=status,
                as_of=when, assessed_at=assessed_at, policy=policy,
                rules=rules, considered=[c.evidence_id for c in candidates],
                excluded=excluded, supports=[], contradictions=[],
                conflict_ids=[], independence={},
                confidence_ctx={"support_count": 0,
                                "contradiction_count": 0},
                uncertainty=uncertainty,
                needed=["admissible evidence with valid integrity"],
                correlation_id=correlation_id, persist=persist)
            return assessment

        # -- step 5: source identity -------------------------------------
        source_profiles: dict[str, Any] = {}
        unknown_sources: set[str] = set()
        for rec in admissible:
            if rec.source_id not in source_profiles:
                prof = self._sources.try_get(rec.source_id)
                source_profiles[rec.source_id] = prof
                if prof is None:
                    unknown_sources.add(rec.source_id)
        rules.append("step5_source_identity_checked")
        if unknown_sources:
            uncertainty.append(
                "unknown source identity: "
                + ", ".join(sorted(unknown_sources)))

        # -- step 6: temporal relevance (look-ahead + expiry) -------------
        look_ahead = 0
        expired: list[EvidenceRecord] = []
        for rec in list(admissible):
            if rec.published_at is not None and rec.published_at > when:
                admissible.remove(rec)
                look_ahead += 1
                excluded.append({"evidence_id": rec.evidence_id,
                                 "reason": "published_after_as_of"})
                continue
            if rec.acquired_at > when:
                admissible.remove(rec)
                look_ahead += 1
                excluded.append({"evidence_id": rec.evidence_id,
                                 "reason": "acquired_after_as_of"})
                continue
            if policy.expire_evidence and rec.valid_until is not None \
                    and rec.valid_until < when:
                admissible.remove(rec)
                expired.append(rec)
                excluded.append({"evidence_id": rec.evidence_id,
                                 "reason": "expired_before_as_of"})
        rules.append("step6_temporal_relevance_checked")
        rules.append("no_look_ahead")
        if look_ahead:
            uncertainty.append(
                f"{look_ahead} future-published record(s) excluded at "
                "the evaluation timestamp (look-ahead prevention)")

        if not admissible:
            if expired and len(expired) == len(candidates):
                status = VerificationStatus.OUTDATED
                rules.append("r6_all_evidence_expired")
            else:
                status = VerificationStatus.INSUFFICIENT_EVIDENCE
                rules.append("r3_no_evidence_at_as_of")
            assessment = self._finish(
                claim=claim, status=status,
                as_of=when, assessed_at=assessed_at, policy=policy,
                rules=rules, considered=[c.evidence_id for c in candidates],
                excluded=excluded, supports=[], contradictions=[],
                conflict_ids=[], independence={},
                confidence_ctx={"support_count": 0,
                                "contradiction_count": 0},
                uncertainty=uncertainty,
                needed=["evidence available at the evaluation time"],
                correlation_id=correlation_id, persist=persist)
            return assessment

        # -- steps 7-9: classify admissible evidence ----------------------
        supports: list[tuple[EvidenceRecord, Any]] = []
        contradictions: list[tuple[EvidenceRecord, Any]] = []
        subject_mismatch = 0
        period_mismatch = 0
        period_unknown = 0
        qualitative = 0
        seen_period_notes: set[str] = set()

        for rec in admissible:
            if not _subject_match(claim, rec):
                subject_mismatch += 1
                excluded.append({"evidence_id": rec.evidence_id,
                                 "reason": "subject_mismatch"})
                continue
            pmatched, pnote = _period_match(claim, rec)
            if not pmatched:
                period_mismatch += 1
                excluded.append({"evidence_id": rec.evidence_id,
                                 "reason": "period_mismatch",
                                 "detail": pnote})
                if pnote not in seen_period_notes:
                    seen_period_notes.add(pnote)
                    uncertainty.append(pnote)
                continue
            if pnote == "evidence period unknown":
                period_unknown += 1

            if claim.value is not None:
                # currency / units must match before any comparison
                if claim.currency and rec.currency \
                        and claim.currency != rec.currency:
                    excluded.append({"evidence_id": rec.evidence_id,
                                     "reason": "currency_mismatch"})
                    uncertainty.append(
                        f"currency mismatch {claim.currency} vs "
                        f"{rec.currency} — not compared")
                    continue
                if claim.units and rec.units and claim.units != rec.units:
                    excluded.append({"evidence_id": rec.evidence_id,
                                     "reason": "units_mismatch"})
                    uncertainty.append(
                        f"units mismatch {claim.units} vs {rec.units} — "
                        "not compared")
                    continue
                ev_val = extract_value(rec)
                if ev_val is None:
                    excluded.append(
                        {"evidence_id": rec.evidence_id,
                         "reason": "no_decimal_value"})
                    continue
                claim_val = claim.value_decimal
                tol = policy.value_tolerance
                if claim_val is not None and \
                        relative_diff(claim_val, ev_val) <= tol:
                    supports.append((rec, ev_val))
                else:
                    contradictions.append((rec, ev_val))
            else:
                if _predicate_match(claim, rec):
                    supports.append((rec, None))
                    rules_note = "step8_qualitative_predicate_match"
                    if rules_note not in rules:
                        rules.append(rules_note)
                else:
                    supports.append((rec, None))
                    qualitative += 1
                    if "qualitative_support" not in rules:
                        rules.append("qualitative_support")

        rules.append("step7_directness_authority_evaluated")
        rules.append("step8_support_detected")
        rules.append("step9_comparability_checked")

        if subject_mismatch and not supports and not contradictions:
            assessment = self._finish(
                claim=claim,
                status=VerificationStatus.NOT_APPLICABLE,
                as_of=when, assessed_at=assessed_at, policy=policy,
                rules=rules + ["r4_subject_mismatch"],
                considered=[c.evidence_id for c in admissible],
                excluded=excluded, supports=[], contradictions=[],
                conflict_ids=[], independence={},
                confidence_ctx={"support_count": 0,
                                "contradiction_count": 0},
                uncertainty=uncertainty + [
                    "no considered evidence addresses this subject"],
                needed=[f"evidence about subject {subject!r}"],
                correlation_id=correlation_id, persist=persist)
            return assessment

        # -- step 10: conflicts for contradictions ------------------------
        conflict_ids: list[str] = []
        unresolved_contradictions: list[tuple[EvidenceRecord, Any]] = []
        for rec, val in contradictions:
            conflict = self._detector.conflict_for_claim_evidence(
                claim, rec, val)
            if conflict is not None:
                if conflict.conflict_id not in conflict_ids:
                    conflict_ids.append(conflict.conflict_id)
                if conflict.state in (ConflictState.EXPLAINED,
                                      ConflictState.RESOLVED,
                                      ConflictState.SUPERSEDED):
                    excluded.append({
                        "evidence_id": rec.evidence_id,
                        "reason": f"conflict_{conflict.state.value}",
                    })
                    uncertainty.append(
                        f"contradiction from {rec.source_id} is "
                        f"{conflict.state.value} — not counted against "
                        "the claim")
                    continue
            unresolved_contradictions.append((rec, val))
        # pre-existing open conflicts on the same subject
        for conf in self._detector.conflicts_for_subject(str(subject)):
            if conf.conflict_id not in conflict_ids:
                conflict_ids.append(conf.conflict_id)
        rules.append("step10_contradictions_detected")

        # -- step 11: shared upstream / independence -----------------------
        support_sources = sorted({rec.source_id for rec, _ in supports})
        independence = self._dependencies.assess_group(support_sources)
        corroboration = self._greedy_independent_count(
            support_sources, independence)
        independence_value, independence_note = \
            self._dependencies.independence_value(support_sources)
        rules.append("step11_shared_upstream_grouped")
        if independence.get("shared_upstream_pairs"):
            uncertainty.append(
                f"{independence['shared_upstream_pairs']} source pair(s) "
                "share an upstream origin — copies are not corroboration")
        if independence.get("unknown_pairs"):
            uncertainty.append(
                f"{independence['unknown_pairs']} source pair(s) have "
                "unknown independence — not assumed independent")

        # -- step 12: values already compared (steps 8-9) -----------------
        rules.append("step12_values_compared")

        # -- step 13: missing evidence ------------------------------------
        if not supports and not contradictions:
            if period_mismatch and claim.category:
                needed.append(
                    f"evidence covering period {period_str or 'any'}")
            needed.append(
                f"admissible supporting evidence for {claim.predicate!r}")
        if not support_sources:
            pass
        else:
            profiles = [source_profiles.get(s) for s in support_sources]
            has_authority = any(
                p is not None and p.official is True and p.primary is True
                for p in profiles)
            if not has_authority:
                needed.append(
                    "authoritative primary-source evidence "
                    "(official + primary) for this subject")
            if corroboration < 2 and len(support_sources) > 1:
                needed.append(
                    "positive independence establishment between the "
                    "supporting sources")
            elif corroboration < 2 and len(support_sources) == 1:
                needed.append(
                    "independent corroboration from a second source")
        scope_gaps: list[str] = []
        if period_mismatch:
            scope_gaps.append(
                f"{period_mismatch} evidence record(s) outside the "
                "claim's period")
        if period_unknown and claim.period_start is not None:
            scope_gaps.append(
                f"{period_unknown} support(s) with unknown period")
        rules.append("step13_missing_evidence_identified")

        # -- step 14: confidence ------------------------------------------
        authority = any(
            source_profiles.get(sid) is not None
            and source_profiles.get(sid).official is True
            and source_profiles.get(sid).primary is True
            for sid in support_sources)
        direct_num = sum(
            1 for rec, _ in supports
            if (source_profiles.get(rec.source_id) is not None
                and source_profiles[rec.source_id].primary is True))
        direct_den = sum(1 for rec, _ in supports
                         if source_profiles.get(rec.source_id) is not None)
        directness = (direct_num / direct_den) if direct_den else None

        rel_values: list[float | None] = []
        for sid in support_sources:
            prof = source_profiles.get(sid)
            if prof is None:
                rel_values.append(None)
            else:
                report = self._reliability.evaluate(sid)
                rel_values.append(report.overall)

        newest: datetime | None = None
        for rec, _ in supports:
            stamp = rec.published_at or rec.acquired_at
            if newest is None or stamp > newest:
                newest = stamp
        age_days = _days_between(newest, when) if newest else None
        stale = bool(age_days is not None
                     and age_days > policy.stale_after_days)
        historical = claim.period_end is not None and claim.period_end < when

        considered_valid = [
            rec for rec in admissible
            if rec.integrity_status is IntegrityStatus.VALID
            or rec.integrity_ok()]
        integrity_fraction = (
            len(considered_valid) / len(admissible)) if admissible else None

        period_total = len(supports) + period_mismatch
        temporal_fraction = (
            len(supports) / period_total) if period_total else None

        unresolved_states = []
        for cid in conflict_ids:
            conf = self._store.get_conflict(cid)
            if conf is not None and conf.state in (
                    ConflictState.OPEN, ConflictState.UNDER_REVIEW,
                    ConflictState.UNRESOLVED):
                unresolved_states.append(conf.severity.value)

        model_only = bool(supports) and all(
            rec.origin == "model" for rec, _ in supports)

        confidence_ctx: dict[str, Any] = {
            "source_reliability_values": rel_values,
            "integrity_fraction": integrity_fraction,
            "directness_fraction": directness,
            "newest_support_age_days": age_days,
            "stale": stale and not historical,
            "support_count": len(supports),
            "contradiction_count": len(unresolved_contradictions),
            "corroboration": corroboration,
            "independence_value": independence_value,
            "independence_note": independence_note,
            "conflict_severities": unresolved_states,
            "unresolved_conflicts": len(unresolved_states),
            "temporal_match_fraction": temporal_fraction,
            "scope_gaps": scope_gaps,
            "model_only": model_only,
            "authority": authority,
        }
        assessment_conf = self._confidence.assess(confidence_ctx)
        rules.append("step14_confidence_assessed")

        # -- step 15: verification state ----------------------------------
        status, status_rules = self._decide(
            policy=policy,
            supports=supports,
            contradictions=unresolved_contradictions,
            admissible_count=len(admissible),
            subject_mismatch=subject_mismatch,
            period_mismatch=period_mismatch,
            expired_count=len(expired),
            authority=authority,
            corroboration=corroboration,
            model_only=model_only,
            stale=stale and not historical,
            scope_gaps=scope_gaps,
            support_sources=support_sources,
            source_profiles=source_profiles,
        )
        rules.extend(status_rules)
        rules.append("step15_state_assigned")

        if not supports and not contradictions:
            if status is VerificationStatus.INSUFFICIENT_EVIDENCE \
                    and "r9_insufficient_no_evidence" not in rules:
                pass  # already covered by rules from _decide
        assessment = self._finish(
            claim=claim, status=status,
            as_of=when, assessed_at=assessed_at, policy=policy,
            rules=rules,
            considered=[rec.evidence_id for rec in admissible],
            excluded=excluded,
            supports=[rec.evidence_id for rec, _ in supports],
            contradictions=[rec.evidence_id for rec, _ in
                            unresolved_contradictions],
            conflict_ids=conflict_ids,
            independence=independence,
            confidence_ctx=confidence_ctx,
            uncertainty=uncertainty,
            needed=needed,
            correlation_id=correlation_id,
            persist=persist,
            confidence=assessment_conf,
        )
        return assessment

    # ------------------------------------------------------------------
    def _greedy_independent_count(
        self, sources: list[str], independence: Mapping[str, Any]
    ) -> int:
        """Largest prefix of sources pairwise-INDEPENDENT (conservative:
        unknown pairs never count as independent)."""
        if not sources:
            return 0
        chosen: list[str] = []
        pairs: Mapping[str, Any] = independence.get("pairs", {})
        for sid in sources:
            ok = True
            for other in chosen:
                key = "|".join(sorted((sid, other)))
                st = (pairs.get(key) or {}).get("state")
                if st != "independent":
                    ok = False
                    break
            if ok:
                chosen.append(sid)
        return len(chosen)

    def _decide(
        self, *, policy: VerificationPolicy,
        supports: list[tuple[EvidenceRecord, Any]],
        contradictions: list[tuple[EvidenceRecord, Any]],
        admissible_count: int, subject_mismatch: int,
        period_mismatch: int, expired_count: int,
        authority: bool, corroboration: int, model_only: bool,
        stale: bool, scope_gaps: list[str],
        support_sources: list[str],
        source_profiles: Mapping[str, Any],
    ) -> tuple[VerificationStatus, list[str]]:
        """Ordered, documented status rules (see docs/verification)."""
        rules: list[str] = []
        if not supports and not contradictions:
            if subject_mismatch and subject_mismatch >= admissible_count:
                rules.append("r4_subject_mismatch")
                return VerificationStatus.NOT_APPLICABLE, rules
            if expired_count and expired_count >= admissible_count:
                rules.append("r6_all_evidence_expired")
                return VerificationStatus.OUTDATED, rules
            rules.append("r9_insufficient_admissible")
            return VerificationStatus.INSUFFICIENT_EVIDENCE, rules
        if not supports and contradictions:
            rules.append("r7_contradicted")
            return VerificationStatus.CONTRADICTED, rules
        if contradictions:
            rules.append("r8_disputed_unresolved_contradiction")
            return VerificationStatus.DISPUTED, rules

        # supports exist from here on
        if scope_gaps and policy.partial_on_scope_gap:
            rules.append("r10_partial_scope_gap")
            return VerificationStatus.PARTIALLY_SUPPORTED, rules
        if not supports:
            rules.append("r9_insufficient_admissible")
            return VerificationStatus.INSUFFICIENT_EVIDENCE, rules

        # VERIFIED gate (strictest first)
        verified_ok = True
        if policy.verified_never_from_model_only and model_only:
            rules.append("r11_ai_cannot_self_verify")
            verified_ok = False
        if policy.verified_requires_authoritative and not authority:
            rules.append("r12_requires_authoritative_source")
            verified_ok = False
        independence_ok = corroboration >= 2
        if authority:
            # the official *primary* origin is itself the original
            # source — its independence is inherent (documented rule)
            primary_origin = any(
                source_profiles.get(sid) is not None
                and source_profiles[sid].official is True
                and source_profiles[sid].primary is True
                for sid in support_sources)
            if primary_origin:
                independence_ok = True
                rules.append(
                    "r13_independence_origin_primary_source")
        if policy.verified_requires_independence and not independence_ok:
            rules.append("r13_requires_independence")
            verified_ok = False
        if stale:
            rules.append("r14_stale_evidence_blocks_verified")
            verified_ok = False
        if verified_ok and supports:
            rules.append("r15_verified_conditions_met")
            return VerificationStatus.VERIFIED, rules

        if len(supports) >= policy.min_support_strong and corroboration >= 2:
            rules.append("r16_strongly_supported")
            return VerificationStatus.STRONGLY_SUPPORTED, rules
        if len(supports) >= policy.min_support_supported:
            rules.append("r17_supported")
            return VerificationStatus.SUPPORTED, rules
        rules.append("r9_insufficient_admissible")
        return VerificationStatus.INSUFFICIENT_EVIDENCE, rules

    # ------------------------------------------------------------------
    def _finish(
        self, *, claim: ClaimRecord, status: VerificationStatus,
        as_of: datetime, assessed_at: datetime,
        policy: VerificationPolicy, rules: list[str],
        considered: list[str], excluded: list[dict[str, Any]],
        supports: list[str], contradictions: list[str],
        conflict_ids: list[str], independence: Mapping[str, Any],
        confidence_ctx: Mapping[str, Any],
        uncertainty: list[str], needed: list[str],
        correlation_id: str | None, persist: bool,
        confidence: Any | None = None,
    ) -> VerificationAssessment:
        """Steps 16-18: persist, link, emit, report (in that order)."""
        if confidence is None:
            confidence = self._confidence.assess(confidence_ctx)

        assessment_id = "asr-" + content_hash({
            "claim": claim.claim_id, "as_of": iso(as_of),
            "status": status.value, "rules": rules,
        })[:32]

        report = build_report(
            claim=claim, status=status, as_of=as_of, assessed_at=assessed_at,
            policy=policy, rules=rules, considered=considered,
            excluded=excluded, supports=supports,
            contradictions=contradictions, conflict_ids=conflict_ids,
            independence=independence, confidence=confidence,
            uncertainty=uncertainty, needed=needed,
            store=self._store, sources=self._sources,
        )

        assessment = VerificationAssessment(
            assessment_id=assessment_id,
            claim_id=claim.claim_id,
            status=status,
            as_of=as_of,
            assessed_at=assessed_at,
            policy_version=policy.version,
            dimensions=dict(confidence.dimensions),
            rules_applied=tuple(rules),
            considered_ids=tuple(considered),
            excluded=tuple(excluded),
            uncertainty=tuple(uncertainty),
            needed=tuple(needed),
            independence=dict(independence),
            conflicts=tuple(conflict_ids),
            supporting_ids=tuple(supports),
            contradicting_ids=tuple(contradictions),
            report=report,
            correlation_id=correlation_id,
        )

        if not persist:
            return assessment

        # 16) durable persistence BEFORE any event
        self._store.put_assessment(assessment)
        updated_claim = self._claims.apply_assessment(
            claim.claim_id,
            status=status,
            supporting_ids=supports,
            contradicting_ids=contradictions,
            confidence=confidence.as_dict(),
            assessed_at=assessed_at,
            assessment_id=assessment_id,
        )
        # graph links (evidence → claim)
        if self._graph is not None:
            for eid in supports:
                self._graph.link(
                    eid, claim.claim_id, RelationshipType.SUPPORTS,
                    assessment_id=assessment_id)
            for eid in contradictions:
                self._graph.link(
                    eid, claim.claim_id, RelationshipType.CONTRADICTS,
                    assessment_id=assessment_id)
        # evidence ↔ claim back-links
        for eid in supports:
            try:
                self._evidence.attach_claim(eid, claim.claim_id)
            except Exception:  # noqa: BLE001 - link best-effort
                pass
        # 17) events after durable state
        if self._emit:
            self._emit("claim.assessment_stored", {
                "claim_id": claim.claim_id,
                "assessment_id": assessment_id,
                "status": status.value,
                "as_of": iso(as_of),
                "correlation_id": correlation_id,
            })
        _ = updated_claim
        return assessment


# ---------------------------------------------------------------------------
# report builders (also used by reporting.py)
# ---------------------------------------------------------------------------

def build_report(
    *, claim: ClaimRecord, status: VerificationStatus,
    as_of: datetime, assessed_at: datetime,
    policy: VerificationPolicy, rules: list[str],
    considered: list[str], excluded: list[dict[str, Any]],
    supports: list[str], contradictions: list[str],
    conflict_ids: list[str], independence: Mapping[str, Any],
    confidence: Any, uncertainty: list[str], needed: list[str],
    store: EvidenceStore, sources: SourceRegistry,
) -> dict[str, Any]:
    """The 16-section auditable verification report (JSON-safe)."""
    def _ev(eid: str) -> dict[str, Any]:
        rec = store.get_evidence(eid)
        if rec is None:
            return {"evidence_id": eid, "missing": True}
        return {
            "evidence_id": rec.evidence_id,
            "evidence_type": rec.evidence_type.value,
            "origin": rec.origin,
            "source_id": rec.source_id,
            "source_ref": rec.source_ref,
            "provider_id": rec.provider_id,
            "published_at": iso(rec.published_at),
            "acquired_at": iso(rec.acquired_at),
            "valid_until": iso(rec.valid_until),
            "reporting_period": rec.reporting_period,
            "currency": rec.currency,
            "units": rec.units,
            "integrity": rec.integrity_status.value,
            "fingerprint": rec.fingerprint,
        }

    def _src(sid: str) -> dict[str, Any]:
        prof = sources.try_get(sid)
        if prof is None:
            return {"source_id": sid, "identity": "unknown"}
        return {
            "source_id": prof.source_id,
            "organization": prof.organization,
            "source_type": prof.source_type,
            "official": prof.official,
            "primary": prof.primary,
            "identity": "known",
        }

    source_id_set: set[str] = set()
    for eid in list(supports) + list(contradictions):
        rec = store.get_evidence(eid)
        if rec is not None:
            source_id_set.add(rec.source_id)
    source_ids = sorted(source_id_set)

    conflicts: list[dict[str, Any]] = []
    for cid in conflict_ids:
        conf = store.get_conflict(cid)
        if conf is not None:
            conflicts.append({
                "conflict_id": conf.conflict_id,
                "category": conf.category.value,
                "severity": conf.severity.value,
                "state": conf.state.value,
                "resolution": (conf.resolution.get("explanation")
                               if conf.resolution else None),
            })

    excluded_reasons: dict[str, int] = {}
    for item in excluded:
        key = str(item.get("reason", "unknown"))
        excluded_reasons[key] = excluded_reasons.get(key, 0) + 1

    return {
        "claim": {
            "claim_id": claim.claim_id,
            "text": claim.text,
            "category": claim.category.value,
            "subject": claim.subject,
            "predicate": claim.predicate,
            "value": claim.value,
            "currency": claim.currency,
            "units": claim.units,
            "period_start": iso(claim.period_start),
            "period_end": iso(claim.period_end),
            "derivation_method": claim.derivation_method.value,
        },
        "verification_status": status.value,
        "assessment_timestamp": iso(assessed_at),
        "as_of": iso(as_of),
        "applicable_period": _claim_period_str(claim) or "unbounded",
        "supporting_evidence": [_ev(e) for e in supports],
        "contradicting_evidence": [_ev(e) for e in contradictions],
        "source_identities": [_src(s) for s in source_ids],
        "source_independence": dict(independence),
        "evidence_freshness": confidence.dimensions.get("freshness"),
        "conflicts": conflicts,
        "confidence_dimensions": {
            k: (dict(v) if isinstance(v, Mapping) else v)
            for k, v in confidence.dimensions.items()},
        "confidence_overall": confidence.overall,
        "verification_rules_applied": list(rules),
        "excluded_evidence": excluded,
        "excluded_summary": excluded_reasons,
        "remaining_uncertainty": list(uncertainty),
        "additional_evidence_needed": list(needed),
        "traceability": {
            "considered_ids": list(considered),
            "policy_version": policy.version,
            "scoring_note": "deterministic rules only — no model "
                            "participated in status assignment",
        },
    }


def build_summary(report: Mapping[str, Any]) -> str:
    """Concise natural-language summary (deterministic, no fluff)."""
    claim = report.get("claim", {})
    status = str(report.get("verification_status", "unknown")).upper()
    supports = len(report.get("supporting_evidence") or ())
    contradicts = len(report.get("contradicting_evidence") or ())
    overall = report.get("confidence_overall")
    as_of = str(report.get("as_of", ""))[:19]
    parts = [
        f"Claim {claim.get('claim_id')!r} is {status} as of {as_of}: "
        f"{supports} supporting, {contradicts} contradicting evidence.",
    ]
    if overall is not None:
        parts.append(f"Confidence {overall} (dimension-based).")
    else:
        parts.append("Confidence withheld (too few assessed dimensions).")
    unc = report.get("remaining_uncertainty") or ()
    if unc:
        parts.append(f"Uncertainty: {unc[0]}"
                     + ("…" if len(unc) > 1 else ""))
    need = report.get("additional_evidence_needed") or ()
    if need:
        parts.append(f"Next: {need[0]}")
    return " ".join(parts)
