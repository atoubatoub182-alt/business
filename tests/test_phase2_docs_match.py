"""Docs ↔ implementation consistency (acceptance: docs must match
implementation)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

ROOT = Path(__file__).resolve().parent.parent


def _read(name: str) -> str:
    path = ROOT / "docs" / name
    assert path.exists(), f"missing doc {name}"
    return path.read_text()


def test_report_sections_doc_matches_code():
    from omar_research import REQUIRED_IDS, SECTION_SPECS
    doc = _read("phase2-report-sections.md")
    assert len(SECTION_SPECS) == 14
    assert len(REQUIRED_IDS) == 14
    for spec in SECTION_SPECS:
        assert f"`{spec.id}`" in doc, (
            f"section id {spec.id} not documented")
        assert spec.title in doc, (
            f"section title {spec.title!r} not documented")


def test_intelligence_doc_matches_agents_and_features():
    from omar_intelligence import AGENTS, FEATURE_IDS
    doc = _read("phase2-intelligence.md")
    assert len(AGENTS) == 8
    assert len(FEATURE_IDS) == 8
    for spec in AGENTS:
        assert f"`{spec.agent_id}`" in doc, (
            f"agent id {spec.agent_id} not documented")
    for fid in FEATURE_IDS:
        assert f"`{fid}`" in doc, (
            f"feature id {fid} not documented")


def test_implementation_map_lists_current_services():
    doc = _read("phase2-implementation-map.md")
    # every registered service id of the six Phase 2 modules
    expected = [
        "finance.instruments", "finance.calendars",
        "finance.capabilities",
        "market.bars", "market.quality", "market.actions",
        "market.availability",
        "analysis.fundamentals", "analysis.technical",
        "analysis.valuation", "analysis.macro",
        "news.intelligence", "news.sources", "news.alerts",
        "news.coverage",
        "research.screening", "research.objects",
        "research.orchestrator", "research.reports",
        "intelligence.agents", "intelligence.service",
        "intelligence.features", "intelligence.mission_control",
    ]
    for svc in expected:
        assert f"`{svc}`" in doc, f"service {svc} not in map doc"


def test_examples_exist_and_documented():
    readme = _read("../examples/README.md") if (
        ROOT / "examples" / "README.md").exists() else ""
    assert readme, "examples/README.md missing"
    examples = sorted((ROOT / "examples").glob("0*.py"))
    assert len(examples) == 4, [e.name for e in examples]
    for ex in examples:
        assert ex.name in readme, f"{ex.name} not in examples README"
        src = ex.read_text()
        assert "def main()" in src
        # examples must be offline: no live http client usage
        assert "requests." not in src
        assert "urllib.request" not in src
