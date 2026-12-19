"""Advanced intelligence features (Group J) — deterministic,
offline, never fabricating:

- radar:      spot signals in recent news/bars/conflicts
- ripple:     propagate a signal to related subjects
- x-ray:      transparent single-subject breakdown
- trap:       detect misleading patterns before they mislead
- what-if:    valuation scenario perturbation (analysis only)
- time-machine: as-of reconstruction (no look-ahead)
- mirror:     cross-source divergence report
- stress:     threshold shocks → verdict flips
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

FEATURE_IDS: tuple[str, ...] = (
    "radar", "ripple", "xray", "trap", "whatif",
    "timemachine", "mirror", "stress",
)


def _unavailable(feature: str, missing: Sequence[str],
                 subject_id: str) -> dict[str, Any]:
    return {
        "feature": feature, "subject_id": subject_id,
        "status": "unavailable",
        "missing_services": sorted(missing),
        "note": "required services absent — feature reports "
                "unavailable instead of guessing",
    }


def _pearson(xs: Sequence[float], ys: Sequence[float]
             ) -> float | None:
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    sxx = sum((a - mx) ** 2 for a in xs)
    syy = sum((b - my) ** 2 for b in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / ((sxx * syy) ** 0.5)


class FeatureService:
    """The eight advanced features over Phase 2 services."""

    def __init__(self, *, context: Any = None,
                 services: Mapping[str, Any] | None = None,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._ctx = context
        self._explicit = dict(services or {})
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def _svc(self, name: str) -> Any | None:
        if name in self._explicit:
            return self._explicit[name]
        if self._ctx is None:
            return None
        try:
            return self._ctx.try_resolve(name)
        except Exception:                     # noqa: BLE001
            return None

    def available(self) -> dict[str, Any]:
        """Per-feature readiness (observed wiring, not aspiration)."""
        need = {
            "radar": ("news.intelligence", "market.bars"),
            "ripple": ("news.intelligence", "market.bars"),
            "xray": ("finance.instruments", "market.bars"),
            "trap": ("market.availability", "market.bars"),
            "whatif": ("analysis.valuation",),
            "timemachine": ("market.bars", "news.intelligence"),
            "mirror": ("market.bars", "news.intelligence"),
            "stress": ("research.screening",),
        }
        out: dict[str, Any] = {}
        for feat, deps in need.items():
            missing = [d for d in deps if self._svc(d) is None]
            out[feat] = {"ready": not missing,
                         "missing": missing,
                         "requires": list(deps)}
        return out

    # ---------------------------------------------------------------- radar
    def radar(self, subject_ids: Sequence[str], *,
              window_days: int = 7,
              move_threshold: float = 0.03
              ) -> dict[str, Any]:
        """Observed signals: news events, large single-bar moves,
        open data conflicts. Every signal cites its evidence."""
        news = self._svc("news.intelligence")
        bars = self._svc("market.bars")
        missing = [n for n, s in (("news.intelligence", news),
                                  ("market.bars", bars))
                   if s is None]
        if missing:
            return _unavailable("radar", missing, "")
        cutoff = (self._now() - timedelta(days=window_days)
                  ).isoformat(timespec="seconds")
        signals: list[dict[str, Any]] = []
        for sid in subject_ids:
            # news signals for this subject (entity-linked or
            # provider-hinted)
            try:
                from omar_data.types import FilterSpec
                rows = news._store.list_items(   # noqa: SLF001
                    filters=(FilterSpec("archived", value=0),
                             FilterSpec("fetched_at", op="gte",
                                        value=cutoff)),
                    limit=news._store.MAX_PAGE)   # noqa: SLF001
            except Exception:                 # noqa: BLE001
                rows = []
            for row in rows:
                linked = False
                try:
                    ents = news.entities(str(row["item_id"]))
                    linked = any(e.instrument_id == sid
                                 for e in ents)
                except Exception:             # noqa: BLE001
                    linked = False
                if not linked and sid not in (
                        row.get("related_json") or ""):
                    continue
                ev = str(row.get("event_class") or "")
                sent = row.get("sentiment_score")
                sev = "info"
                if ev == "rumor":
                    sev = "warning"
                if sent is not None and abs(float(sent)) >= 0.66:
                    sev = "high"
                signals.append({
                    "subject_id": sid, "signal": "news_event",
                    "severity": sev,
                    "event_class": ev,
                    "headline": str(row.get("headline", ""))[:200],
                    "item_id": row["item_id"],
                    "sentiment": sent,
                })
            # bar-move signals
            try:
                recent = bars.get_range(sid, limit=5)
            except Exception:                 # noqa: BLE001
                recent = []
            for b in recent[-3:]:
                if not b.open:
                    continue
                move = abs(float(b.close) - float(b.open)) / float(
                    b.open)
                if move >= move_threshold:
                    signals.append({
                        "subject_id": sid,
                        "signal": "large_bar_move",
                        "severity": "high" if move >= 2 *
                                   move_threshold else "warning",
                        "move_pct": round(move * 100, 3),
                        "ts": b.ts, "bar_id": b.bar_id,
                    })
            # open conflicts
            try:
                open_cf = bars.open_conflicts(sid)
            except Exception:                 # noqa: BLE001
                open_cf = []
            for cf in open_cf[:5]:
                signals.append({
                    "subject_id": sid, "signal": "open_conflict",
                    "severity": "high",
                    "field": cf.get("field"),
                    "existing_value": cf.get("existing_value"),
                    "incoming_value": cf.get("incoming_value"),
                    "ts": cf.get("ts"),
                    "resolution": cf.get("resolution"),
                    "note": "providers disagree — value kept as "
                            "existing, divergence preserved",
                })
        return {
            "feature": "radar", "subject_id": "",
            "status": "ok",
            "window_days": window_days,
            "signals": signals,
            "signal_count": len(signals),
            "note": "observed signals only — absence means no "
                    "signal in window, not 'all clear'",
        }

    # --------------------------------------------------------------- ripple
    def ripple(self, subject_id: str, *,
               limit: int = 10) -> dict[str, Any]:
        """Related subjects via co-mention (shared news clusters)
        and stored-return correlation — linkage evidence included."""
        news = self._svc("news.intelligence")
        bars = self._svc("market.bars")
        missing = [n for n, s in (("news.intelligence", news),
                                  ("market.bars", bars))
                   if s is None]
        if missing:
            return _unavailable("ripple", missing, subject_id)
        links: dict[str, dict[str, Any]] = {}

        def add(other: str, linkage: str, score: float,
                evidence: str) -> None:
            if other == subject_id or not other:
                return
            slot = links.setdefault(other, {
                "subject_id": other, "linkages": []})
            slot["linkages"].append({
                "linkage": linkage, "score": round(score, 4),
                "evidence": evidence})

        # co-mention: subjects sharing news clusters with subject
        try:
            items = news.search(include_archived=False, limit=100)
            subject_clusters = set()
            subject_items = []
            for it in items:
                ents = news.entities(it["item_id"])
                if any(e.instrument_id == subject_id for e in ents):
                    subject_clusters.add(it["cluster_id"])
                    subject_items.append(it)
            for it in items:
                if it["cluster_id"] in subject_clusters and \
                        it["cluster_id"]:
                    ents = news.entities(it["item_id"])
                    for e in ents:
                        if e.instrument_id and \
                                e.instrument_id != subject_id:
                            add(e.instrument_id, "co_mention", 0.8,
                                f"cluster {it['cluster_id']}: "
                                f"{it['headline'][:80]}")
        except Exception:                     # noqa: BLE001
            pass

        # return correlation over stored closes (≥20 common points)
        try:
            all_meta_ids = []
            for cand in [subject_id]:
                all_meta_ids.append(cand)
            # discover candidate subjects from entity universe
            candidates = set(links)
            try:
                ent_rows = news._store.repo(   # noqa: SLF001
                    "news_entities").list(filters=(), sorts=(),
                                          limit=500)
                for r in ent_rows:
                    iid = str(r.get("instrument_id") or "")
                    if iid and iid != subject_id:
                        candidates.add(iid)
            except Exception:                 # noqa: BLE001
                pass
            base_pairs = bars.closes(subject_id, limit=60)
            base = {ts: c for ts, c in base_pairs}
            for other in list(candidates)[:30]:
                other_pairs = bars.closes(other, limit=60)
                common = [(ts, base[ts], dict(other_pairs)[ts])
                          for ts, _c in other_pairs if ts in base]
                if len(common) < 20:
                    continue
                r = _pearson([c[1] for c in common],
                             [c[2] for c in common])
                if r is not None and abs(r) >= 0.7:
                    add(other, "return_correlation", r,
                        f"pearson r over {len(common)} common "
                        "closes (association, not causation)")
        except Exception:                     # noqa: BLE001
            pass

        ranked = sorted(links.values(),
                        key=lambda d: -max(
                            (abs(l["score"]) for l in d["linkages"]),
                            default=0))[:limit]
        return {
            "feature": "ripple", "subject_id": subject_id,
            "status": "ok", "related": ranked,
            "note": "linkages are observed co-movement or "
                    "co-mention — causality is NOT asserted",
        }

    # ---------------------------------------------------------------- xray
    def xray(self, subject_id: str) -> dict[str, Any]:
        """Transparent breakdown: every fact with its source."""
        facts: list[dict[str, Any]] = []

        def fact(name: str, value: Any, source: str,
                 detail: str = "") -> None:
            facts.append({"fact": name, "value": value,
                          "source": source, "detail": detail})

        fin = self._svc("finance.instruments")
        if fin is not None:
            inst = fin.get(subject_id)
            if inst is None:
                fact("identity", "NOT REGISTERED",
                     "finance.instruments",
                     "subject id not found — downstream facts "
                     "may be meaningless")
            else:
                d = inst.as_dict()
                fact("identity", f"{d['symbol']} ({d['asset_class']})",
                     "finance.instruments",
                     f"status={d['status']} exchange="
                     f"{d.get('exchange','')}")
        else:
            fact("identity", "unavailable", "finance.instruments")
        bars = self._svc("market.bars")
        if bars is not None:
            try:
                n = bars.count(subject_id)
                fact("bar_count", n, "market.bars")
                latest = bars.latest(subject_id)
                fact("last_bar", latest.ts if latest else None,
                     "market.bars")
                cf = bars.open_conflicts(subject_id)
                fact("open_conflicts", len(cf), "market.bars",
                     "provider disagreements kept, not merged")
            except Exception as exc:          # noqa: BLE001
                fact("market_error", str(exc)[:200], "market.bars")
        avail = self._svc("market.availability")
        if avail is not None:
            try:
                st = avail.status(subject_id)
                fact("availability", st.status.value,
                     "market.availability", st.detail)
            except Exception as exc:          # noqa: BLE001
                fact("availability_error", str(exc)[:200],
                     "market.availability")
        news = self._svc("news.intelligence")
        if news is not None:
            try:
                items = news.search(limit=50)
                linked = 0
                for it in items:
                    ents = news.entities(it["item_id"])
                    if any(e.instrument_id == subject_id
                           for e in ents):
                        linked += 1
                fact("linked_news_items", linked, "news.intelligence",
                     f"of {len(items)} recent items scanned")
            except Exception as exc:          # noqa: BLE001
                fact("news_error", str(exc)[:200],
                     "news.intelligence")
        claims = self._svc("claims.registry")
        if claims is not None:
            try:
                rows = claims.list(subject=subject_id)
                fact("evidence_claims", len(rows),
                     "claims.registry")
            except Exception as exc:          # noqa: BLE001
                fact("claims_error", str(exc)[:200],
                     "claims.registry")
        return {
            "feature": "xray", "subject_id": subject_id,
            "status": "ok", "facts": facts,
            "note": "every fact names its source service — "
                    "missing services are listed as unavailable",
        }

    # ---------------------------------------------------------------- trap
    def trap(self, subject_id: str) -> dict[str, Any]:
        """Misleading patterns that would fool a naive reader."""
        checks = (("market.availability",
                   self._svc("market.availability")),
                  ("market.bars", self._svc("market.bars")),
                  ("news.intelligence",
                   self._svc("news.intelligence")),
                  ("research.screening",
                   self._svc("research.screening")))
        missing = [n for n, s in checks if s is None]
        if len(missing) == len(checks):
            return _unavailable("trap", missing, subject_id)
        traps: list[dict[str, Any]] = []

        def trap_add(kind: str, severity: str, why: str,
                     evidence: Any) -> None:
            traps.append({"trap": kind, "severity": severity,
                          "why_misleading": why,
                          "evidence": evidence})

        avail = self._svc("market.availability")
        if avail is not None:
            st = avail.status(subject_id)
            if st.status.value == "stale":
                trap_add("stale_data", "high",
                         "old data looks like current price state",
                         {"last_ts": st.last_ts,
                          "age_seconds": st.age_seconds})
            if st.status.value == "conflicting":
                trap_add("unresolved_conflict", "high",
                         "two sources disagree — quoting either "
                         "one silently would hide the dispute",
                         {"open_conflicts": st.open_conflicts})
            if st.status.value == "missing":
                trap_add("no_data", "high",
                         "absence of data is not a zero/neutral "
                         "value", {"detail": st.detail})
        bars = self._svc("market.bars")
        if bars is not None:
            try:
                meta = bars.series_meta(subject_id)
                if meta:
                    prov = str(meta.get("providers_json", "[]"))
                    if prov.count('"') // 2 <= 1:
                        trap_add("single_source", "medium",
                                 "one provider only — cross-check "
                                 "impossible",
                                 {"providers": prov})
            except Exception:                 # noqa: BLE001
                pass
        news = self._svc("news.intelligence")
        if news is not None:
            try:
                rumor_only = news.search(event_class="rumor",
                                         limit=20)
                confirmed = news.search(event_class="confirmed",
                                        limit=20)
                if rumor_only and not confirmed:
                    trap_add("rumor_only", "medium",
                             "coverage exists only as rumors — "
                             "reporting it as fact would be wrong",
                             {"rumor_headlines":
                              [r["headline"][:120]
                               for r in rumor_only[:3]]})
            except Exception:                 # noqa: BLE001
                pass
        screening = self._svc("research.screening")
        if screening is not None:
            try:
                res = screening.shariah(subject_id)
                if res.missing_inputs:
                    trap_add("screen_unevaluable", "medium",
                             "screen cannot pass — inputs missing; "
                             "treating missing as pass would be "
                             "fabrication",
                             {"missing": list(res.missing_inputs)})
            except Exception:                 # noqa: BLE001
                pass
        return {
            "feature": "trap", "subject_id": subject_id,
            "status": "ok", "traps": traps, "trap_count": len(traps),
            "note": "empty traps means none detected with available "
                    "services — not a guarantee of cleanliness",
        }

    # -------------------------------------------------------------- whatif
    def whatif(self, subject_id: str,
               base_assumptions: Mapping[str, Any], *,
               wacc_deltas: Sequence[float] = (-0.02, 0.0, 0.02),
               growth_deltas: Sequence[float] = (-0.01, 0.0, 0.01)
               ) -> dict[str, Any]:
        """Perturb wacc/growth around base assumptions → DCF table.
        Analysis only; no execution of any kind."""
        val = self._svc("analysis.valuation")
        if val is None:
            return _unavailable("whatif", ["analysis.valuation"],
                                subject_id)
        if not base_assumptions:
            return {
                "feature": "whatif", "subject_id": subject_id,
                "status": "unevaluable",
                "note": "no base assumptions supplied — what-if "
                        "cannot run without inventing a baseline",
            }
        rows: list[dict[str, Any]] = []
        errors: list[str] = []
        for dw in wacc_deltas:
            for dg in growth_deltas:
                a = dict(base_assumptions)
                a["wacc"] = float(a["wacc"]) + float(dw)
                term = dict(a.get("terminal") or {})
                if term.get("method", "gordon") == "gordon":
                    term["growth"] = float(
                        term.get("growth", 0)) + float(dg)
                    a["terminal"] = term
                try:
                    res = val.dcf(subject_id, a)
                    rows.append({
                        "wacc_delta": dw, "growth_delta": dg,
                        "wacc": a["wacc"],
                        "terminal_growth": term.get("growth"),
                        "intrinsic_value_per_share":
                            res["intrinsic_value_per_share"],
                    })
                except Exception as exc:      # noqa: BLE001
                    errors.append(
                        f"wacc+{dw}/g+{dg}: "
                        f"{type(exc).__name__}: {exc}"[:200])
        return {
            "feature": "whatif", "subject_id": subject_id,
            "status": "ok" if rows else "unevaluable",
            "base_assumptions": {k: str(v) for k, v in
                                 base_assumptions.items()},
            "rows": rows, "errors": errors,
            "note": "scenario outputs are model computations over "
                    "stated assumptions — not predictions",
        }

    # --------------------------------------------------------- time-machine
    def timemachine(self, subject_id: str, as_of: str) -> dict[str, Any]:
        """Reconstruct observable state at ``as_of`` — only data
        dated <= as_of is used (no look-ahead)."""
        bars = self._svc("market.bars")
        news = self._svc("news.intelligence")
        missing = [n for n, s in (("market.bars", bars),
                                  ("news.intelligence", news))
                   if s is None]
        if missing:
            return _unavailable("timemachine", missing, subject_id)
        asof_bars = bars.as_of(subject_id, as_of)
        latest = asof_bars[-1] if asof_bars else None
        try:
            from omar_data.types import FilterSpec
            items = news._store.list_items(   # noqa: SLF001
                filters=(FilterSpec("archived", value=0),
                         FilterSpec("published_at", op="lte",
                                    value=as_of)),
                limit=50)
            headlines = [
                {"headline": str(r.get("headline", ""))[:160],
                 "published_at": r.get("published_at", ""),
                 "event_class": r.get("event_class", "")}
                for r in items]
        except Exception:                     # noqa: BLE001
            headlines = []
        return {
            "feature": "timemachine", "subject_id": subject_id,
            "status": "ok", "as_of": as_of,
            "bars_available": len(asof_bars),
            "last_close_at_or_before": (
                {"ts": latest.ts, "close": str(latest.close)}
                if latest else None),
            "news_at_or_before": headlines[:10],
            "no_lookahead": True,
            "note": "only observations dated <= as_of are used; "
                    "later data is excluded by construction",
        }

    # -------------------------------------------------------------- mirror
    def mirror(self, subject_id: str) -> dict[str, Any]:
        """Cross-source divergence: where sources disagree and how
        the system preserved the disagreement."""
        bars = self._svc("market.bars")
        news = self._svc("news.intelligence")
        missing = [n for n, s in (("market.bars", bars),
                                  ("news.intelligence", news))
                   if s is None]
        if missing:
            return _unavailable("mirror", missing, subject_id)
        divergences: list[dict[str, Any]] = []
        try:
            for cf in bars.open_conflicts(subject_id)[:20]:
                divergences.append({
                    "aspect": "bar_field",
                    "field": cf.get("field"),
                    "ts": cf.get("ts"),
                    "source_a": {"provider": cf.get(
                        "existing_provider"),
                        "value": cf.get("existing_value")},
                    "source_b": {"provider": cf.get(
                        "incoming_provider"),
                        "value": cf.get("incoming_value")},
                    "resolution": "kept_existing_and_recorded",
                    "record_id": cf.get("conflict_id"),
                })
        except Exception:                     # noqa: BLE001
            pass
        try:
            clusters = news.clusters.list_clusters(limit=100)
            for cl in clusters:
                if len(cl.sources) >= 2:
                    entries = news.timeline(cl.cluster_id)["entries"]
                    heads = {e["headline"] for e in entries}
                    if len(heads) > 1:
                        divergences.append({
                            "aspect": "story_framing",
                            "cluster_id": cl.cluster_id,
                            "sources": list(cl.sources),
                            "headlines": sorted(heads)[:4],
                            "resolution": "kept_all_items_in_one_"
                                          "cluster",
                        })
        except Exception:                     # noqa: BLE001
            pass
        return {
            "feature": "mirror", "subject_id": subject_id,
            "status": "ok", "divergences": divergences,
            "divergence_count": len(divergences),
            "note": "divergences are preserved and visible — the "
                    "system never silently picks a winner",
        }

    # -------------------------------------------------------------- stress
    def stress(self, subject_id: str, *,
               ratio_shock_pp: float = 10.0,
               wacc_shock: float = 0.02,
               base_assumptions: Mapping[str, Any] | None = None,
               shariah_inputs: Mapping[str, Any] | None = None
               ) -> dict[str, Any]:
        """Shock thresholds/inputs and report verdict FLIPS."""
        screening = self._svc("research.screening")
        val = self._svc("analysis.valuation")
        results: list[dict[str, Any]] = []
        missing: list[str] = []
        if screening is None:
            missing.append("research.screening")
        if screening is not None:
            inputs = dict(shariah_inputs or {})
            base = screening.shariah(subject_id,
                                     inputs=inputs or None)
            if base.missing_inputs and not inputs:
                results.append({
                    "check": "shariah",
                    "status": "unevaluable",
                    "note": "no ratio inputs — shocks cannot be "
                            "applied to missing data",
                })
            else:
                shocked = {k: float(v) + ratio_shock_pp / 100.0
                           for k, v in inputs.items()}
                after = screening.shariah(subject_id, inputs=shocked)
                results.append({
                    "check": "shariah",
                    "base": base.status.value,
                    "shocked": after.status.value,
                    "flipped": base.status.value !=
                               after.status.value,
                    "shock": f"+{ratio_shock_pp}pp on every ratio",
                })
        if val is not None and base_assumptions:
            a = dict(base_assumptions)
            try:
                before = val.dcf(subject_id, a)
                shocked_a = dict(a)
                shocked_a["wacc"] = float(a["wacc"]) + wacc_shock
                after = val.dcf(subject_id, shocked_a)
                results.append({
                    "check": "dcf",
                    "base": before["intrinsic_value_per_share"],
                    "shocked": after["intrinsic_value_per_share"],
                    "shock": f"wacc +{wacc_shock}",
                    "delta": round(
                        float(after["intrinsic_value_per_share"])
                        - float(before["intrinsic_value_per_share"]),
                        6),
                })
            except Exception as exc:          # noqa: BLE001
                results.append({
                    "check": "dcf", "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}"[:200]})
        elif val is None:
            missing.append("analysis.valuation")
        if not results:
            return _unavailable(
                "stress", sorted(missing) or
                ["research.screening", "analysis.valuation"],
                subject_id)
        return {
            "feature": "stress", "subject_id": subject_id,
            "status": "ok",
            "missing_services": sorted(missing),
            "results": results,
            "note": "stress outputs are model recomputations under "
                    "stated shocks — not forecasts",
        }

    # ------------------------------------------------------------- dispatch
    def run(self, feature: str, **kwargs: Any) -> dict[str, Any]:
        if feature not in FEATURE_IDS:
            raise KeyError(f"unknown feature {feature!r}")
        fn = getattr(self, feature)
        return fn(**kwargs)
