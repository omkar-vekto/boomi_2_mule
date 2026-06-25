"""
Dell Boomi → Mule 4 — Risk Analyst Agent (deterministic, no LLM)

Annotates IR elements with risk, confidence, and manual intervention flags.
"""
from __future__ import annotations

from typing import Any, Dict, List

import logging

from boomi_mule_converter.ir.schema import IntermediateRepresentation

from boomi_mule_converter.branding import LOG_ROOT

logger = logging.getLogger(LOG_ROOT)


class RiskAnalystAgent:
    """Rule-based risk scoring only — no LLM enrichment."""

    def analyse(self, ir: IntermediateRepresentation) -> Dict[str, Any]:
        return self._deterministic_risk(ir)

    def _deterministic_risk(self, ir: IntermediateRepresentation) -> Dict[str, Any]:
        process_risks = []
        for p in ir.processes:
            if p.complexity_score >= 8 or p.requires_ai:
                level = "high"
            elif p.complexity_score >= 5:
                level = "medium"
            else:
                level = "low"
            process_risks.append({
                "process_id": p.process_id,
                "name": p.name,
                "risk_level": level,
                "reason": (
                    f"Complexity score {p.complexity_score}/10, "
                    f"requires_ai={p.requires_ai}"
                ),
                "confidence": p.confidence,
            })

        transform_risks = []
        for xf in ir.transformations:
            if xf.transform_type.value in ("java", "xslt") and xf.raw_source:
                lines = len(xf.raw_source.splitlines())
                level = "high" if lines > 100 else "medium" if lines > 20 else "low"
            else:
                level = "low"
            transform_risks.append({
                "transform_id": xf.transform_id,
                "name": xf.name,
                "risk_level": level,
                "reason": f"Transform type {xf.transform_type.value}",
            })

        high_count = sum(
            1 for r in process_risks + transform_risks if r["risk_level"] == "high"
        )
        mid_count = sum(
            1 for r in process_risks + transform_risks if r["risk_level"] == "medium"
        )
        overall = (
            "high" if high_count > 0 else "medium" if mid_count > 2 else "low"
        )

        manual_items = [
            {"item_id": r["process_id"], "type": "process", "reason": r["reason"]}
            for r in process_risks
            if r["risk_level"] == "high"
        ] + [
            {"item_id": r["transform_id"], "type": "transform", "reason": r["reason"]}
            for r in transform_risks
            if r["risk_level"] == "high"
        ]

        logger.info(
            "[RISK] Deterministic: %s high, %s medium",
            high_count,
            mid_count,
        )

        return {
            "process_risks": process_risks,
            "transform_risks": transform_risks,
            "overall_risk": overall,
            "manual_intervention_items": manual_items,
            "summary": (
                f"{high_count} high-risk, {mid_count} medium-risk items "
                "(deterministic scoring)."
            ),
        }
