"""Report generation backend — 14 required sections.

Section content is assembled from real step outputs only; absent
data renders as an explicit UNEVALUABLE note. Required sections
missing → the report is marked incomplete (never silently omitted).
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Mapping

from .store import ResearchStore
from .types import ResearchReport, SectionSpec

#: The 14 required sections (ids stable — docs must match).
SECTION_SPECS: tuple[SectionSpec, ...] = (
    SectionSpec("executive_summary", "Executive Summary", True,
                "bottom line, verdict, key numbers"),
    SectionSpec("methodology", "Methodology", True,
                "sources, models, assumptions, offline status"),
    SectionSpec("instrument_overview", "Instrument Overview", True,
                "canonical identity, exchange, asset class"),
    SectionSpec("market_data_quality", "Market Data & Quality", True,
                "availability, quality scores, conflicts"),
    SectionSpec("price_history", "Price History & Technicals", True,
                "recent prices, indicators, warm-up notes"),
    SectionSpec("fundamental_analysis", "Fundamental Analysis", True,
                "explicit-formula metrics and unevaluable ones"),
    SectionSpec("valuation", "Valuation", True,
                "DCF/relative/dividend with assumptions echoed"),
    SectionSpec("macro_context", "Macro Context", True,
                "classified macro relationships"),
    SectionSpec("news_and_events", "News & Events", True,
                "clusters, event classes, confirmed vs rumor"),
    SectionSpec("screening_results", "Screening Results", True,
                "pass/fail/unevaluable with explanations"),
    SectionSpec("shariah_review", "Shariah Review", True,
                "evidence-based screen or explicit unevaluable"),
    SectionSpec("risk_factors", "Risk Factors", True,
                "risks observed in the data, not advice"),
    SectionSpec("evidence_and_sources", "Evidence & Sources", True,
                "claims, provenance, provider attributions"),
    SectionSpec("limitations_and_disclaimers",
                "Limitations & Disclaimers", True,
                "offline/UNVERIFIED status, no-investment-advice"),
)

SECTION_INDEX = {s.id: s for s in SECTION_SPECS}
REQUIRED_IDS = tuple(s.id for s in SECTION_SPECS if s.required)

_MISSING_NOTE = ("**UNEVALUABLE** — this section's inputs were not "
                 "provided; no content has been fabricated.")


class ReportError(ValueError):
    pass


def _render_value(value: Any, depth: int = 0) -> str:
    if value is None:
        return "_none_"
    if isinstance(value, dict):
        if not value:
            return "_empty_"
        pad = "  " * depth
        lines = []
        for k, v in value.items():
            if isinstance(v, (dict, list, tuple)):
                lines.append(f"{pad}- **{k}**:")
                lines.append(_render_value(v, depth + 1))
            else:
                lines.append(f"{pad}- **{k}**: {v}")
        return "\n".join(lines)
    if isinstance(value, (list, tuple)):
        if not value:
            return "_empty_"
        return "\n".join(f"{pad}- {v}" for v in value
                         for pad in ["  " * depth])
    return str(value)


class ReportService:
    def __init__(self, store: ResearchStore, *,
                 claims: Any | None = None,
                 facts: Any | None = None,
                 now_fn: Any = None) -> None:
        self._store = store
        self._claims = claims
        self._facts = facts
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self.link_errors: list[str] = []

    def _note_link_error(self, kind: str, exc: Exception) -> None:
        if len(self.link_errors) < 20:
            self.link_errors.append(
                f"{kind}: {type(exc).__name__}: {exc}"[:300])

    def build(self, subject_id: str, parts: Mapping[str, Any], *,
              title: str = "", run_id: str = "",
              allow_missing: bool = False) -> ResearchReport:
        """Assemble the 14-section report from ``parts``
        (section_id → content). Missing required sections raise
        unless ``allow_missing`` — in which case they are recorded
        as missing and the report is marked incomplete."""
        sections: dict[str, Any] = {}
        for spec in SECTION_SPECS:
            if spec.id in parts:
                sections[spec.id] = parts[spec.id]
        missing = tuple(s for s in REQUIRED_IDS
                        if s not in sections)
        if missing and not allow_missing:
            raise ReportError(
                f"missing required sections: {', '.join(missing)}")
        now = self._now().isoformat(timespec="seconds")
        report_id = "rp-" + hashlib.sha256(
            f"{subject_id}|{title}|{now}".encode()).hexdigest()[:24]
        report = ResearchReport(
            report_id=report_id, subject_id=subject_id,
            title=title or f"Research report — {subject_id}",
            sections=sections, missing_required=missing,
            created_at=now, run_id=run_id)
        report.rendered_md = self.render(report)
        # -- evidence linkage (optional services, honest failures) --
        evidence_refs: list[str] = []
        if self._claims is not None:
            try:
                claim, _created = self._claims.create(
                    text=(f"Research report {report_id} covers "
                          f"{subject_id}"),
                    category="provenance",
                    subject=subject_id,
                    predicate="research_report",
                    derivation_method="system_derived",
                    extraction={"report_id": report_id,
                                "title": report.title,
                                "sections": len(sections),
                                "complete": not missing},
                )
                evidence_refs.append(
                    getattr(claim, "claim_id", "")
                    or getattr(claim, "id", ""))
            except Exception as exc:          # noqa: BLE001
                self._note_link_error("claims", exc)
        if self._facts is not None and evidence_refs:
            try:
                self._facts.record(
                    subject_id, "research.report_published",
                    report_id,
                    claim_refs=tuple(evidence_refs),
                    metadata={"title": report.title,
                              "complete": not missing},
                )
            except Exception as exc:          # noqa: BLE001
                self._note_link_error("facts", exc)
        report.evidence_refs = tuple(
            r for r in evidence_refs if r)
        self._store.insert_report({
            "report_id": report_id, "subject_id": subject_id,
            "title": report.title,
            "report_json": self._store.dumps(report.as_dict()),
            "rendered_md": report.rendered_md,
            "complete": 1 if report.complete else 0,
            "run_id": run_id, "created_at": now,
        })
        # report_json was written before linkage — refresh it
        try:
            self._store.repo("research_reports").update(
                report_id,
                {"report_json": self._store.dumps(
                    report.as_dict())})
        except Exception as exc:              # noqa: BLE001
            self._note_link_error("report_refresh", exc)
        return report

    def build_from_run(self, subject_id: str,
                       steps: Mapping[str, Any], *,
                       title: str = "",
                       run_id: str = "",
                       allow_missing: bool = True
                       ) -> ResearchReport:
        """Map orchestrator step outputs onto report sections."""
        def uneval(reason: str) -> dict[str, Any]:
            return {"_status": "unevaluable", "reason": reason}

        parts: dict[str, Any] = {}
        identity = steps.get("identity") or {}
        parts["instrument_overview"] = identity or uneval(
            "instrument identity step produced no output")
        quality = steps.get("market_quality") or {}
        price = steps.get("price_history") or {}
        parts["market_data_quality"] = quality or uneval(
            "market quality step produced no output")
        parts["price_history"] = price or uneval(
            "no price history produced")
        tech = steps.get("technicals") or {}
        if tech:
            parts["price_history"] = {**parts["price_history"],
                                      "technicals": tech}
        news = steps.get("news_events") or {}
        parts["news_and_events"] = news or uneval(
            "no news step output")
        valuation = steps.get("valuation_inputs") or {}
        parts["valuation"] = valuation if valuation.get("dcf") \
            else uneval(str(valuation.get("reason")
                            or "valuation not computed — no "
                               "assumptions supplied"))
        screening = steps.get("screening_inputs") or {}
        parts["screening_results"] = screening or uneval(
            "screening step produced no output")
        parts["shariah_review"] = screening or uneval(
            "no Shariah inputs supplied — unevaluable, never "
            "'compliant'")
        parts["fundamental_analysis"] = steps.get(
            "fundamentals") or uneval(
            "fundamental inputs were not part of this run")
        parts["macro_context"] = steps.get("macro") or uneval(
            "macro relationships were not part of this run")
        parts["risk_factors"] = steps.get("risk") or uneval(
            "no risk synthesis step output — see quality/news "
            "sections for observed risk signals")
        parts["evidence_and_sources"] = steps.get(
            "evidence") or uneval(
            "no evidence claims were attached to this run — "
            "provenance comes from ingested source metadata")
        # methodology + disclaimers always renderable honestly
        parts.setdefault("methodology", {
            "approach": "deterministic offline analysis over "
                        "stored Phase 2 data",
            "models": "explicit formulas (fundamentals, DCF, "
                      "indicators) — all assumptions echoed",
            "live_data": "UNVERIFIED offline — no live provider "
                         "calls were made",
        })
        parts.setdefault("limitations_and_disclaimers", {
            "data": "market data quality depends on ingested "
                    "observations; conflicts are kept, not merged",
            "scope": "research support only — not investment "
                     "advice, no trade execution",
            "offline": "provider live status is UNVERIFIED while "
                       "offline",
        })
        parts.setdefault("executive_summary", {
            "subject": subject_id,
            "workflow_steps": {k: (v.get("_status")
                                   if isinstance(v, dict) else "ok")
                               for k, v in steps.items()},
            "note": "see individual sections for detail",
        })
        return self.build(subject_id, parts, title=title,
                          run_id=run_id,
                          allow_missing=allow_missing)

    def render(self, report: ResearchReport) -> str:
        lines = [f"# {report.title}", "",
                 f"- Subject: `{report.subject_id}`",
                 f"- Generated: {report.created_at}",
                 f"- Complete: {'yes' if report.complete else 'NO'}"]
        if report.missing_required:
            lines.append("- Missing required sections: "
                         + ", ".join(report.missing_required))
        lines.append("")
        for spec in SECTION_SPECS:
            lines.append(f"## {spec.title}")
            if spec.id in report.sections:
                content = report.sections[spec.id]
                if isinstance(content, str):
                    lines.append(content)
                else:
                    lines.append(_render_value(content))
            elif spec.required:
                lines.append(_MISSING_NOTE)
            else:
                lines.append("_not provided (optional section)_")
            lines.append("")
        return "\n".join(lines)

    def get(self, report_id: str) -> dict[str, Any] | None:
        row = self._store.get_report(report_id)
        if row is None:
            return None
        return self._store.loads(row.get("report_json"), {})

    def get_rendered(self, report_id: str) -> str | None:
        row = self._store.get_report(report_id)
        if row is None:
            return None
        return str(row.get("rendered_md") or "")

    def list(self, *, subject_id: str = "",
             limit: int = 50) -> list[dict[str, Any]]:
        rows = self._store.list_reports(subject_id=subject_id,
                                        limit=limit)
        return [self._store.loads(r.get("report_json"), {})
                for r in rows]
