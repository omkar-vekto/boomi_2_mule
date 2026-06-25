"""
Dell Boomi → Mule 4 — Planner Agent (deterministic, no LLM)

Analyses the IR and produces a task graph for the workflow engine.
Architecture style and AI routing come from IR + complexity rules only.
"""
from __future__ import annotations

from typing import Any, Dict, List

import logging

from boomi_mule_converter.ir.schema import IntermediateRepresentation

from boomi_mule_converter.branding import LOG_ROOT

logger = logging.getLogger(LOG_ROOT)


class PlannerAgent:
    """
    Plans migration execution from the IR without any LLM calls.
    Outputs a task graph for the WorkflowEngine.
    """

    def plan(
        self,
        ir: IntermediateRepresentation,
        options: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        opts = options or {}
        logger.info(
            "[PLANNER] Planning for: %s | mode=%s",
            ir.solution.name,
            ir.provenance.migration_mode,
        )

        complexity = self._score_complexity(ir)
        architecture_proposal = self._architecture_proposal(ir, complexity)

        task_specs = self._build_task_graph(ir, architecture_proposal, opts)

        return {
            "task_specs": task_specs,
            "architecture_proposal": architecture_proposal,
            "complexity": complexity,
            "summary": self._summarise(ir, complexity, architecture_proposal),
        }

    def _score_complexity(self, ir: IntermediateRepresentation) -> Dict[str, Any]:
        ai_procs = len(ir.get_ai_required_processes())
        xslt_count = sum(
            1
            for x in ir.transformations
            if x.transform_type.value in ("xslt", "esql")
        )
        java_count = sum(
            1 for x in ir.transformations if x.transform_type.value == "java"
        )
        max_steps = max((len(p.steps) for p in ir.processes), default=0)
        overall = min(10, 1 + ai_procs + xslt_count // 2 + java_count * 2 + max_steps // 5)
        return {
            "overall": overall,
            "ai_required_processes": ai_procs,
            "xslt_transforms": xslt_count,
            "java_activities": java_count,
            "max_steps_in_flow": max_steps,
            "requires_ai": overall >= 5,
        }

    def _architecture_proposal(
        self,
        ir: IntermediateRepresentation,
        complexity: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Rule-based architecture proposal — no LLM."""
        style = ir.solution.architecture_style.value
        high_risk = [
            {
                "process_id": p.process_id,
                "name": p.name,
                "reason": f"complexity={p.complexity_score}, requires_ai={p.requires_ai}",
            }
            for p in ir.processes
            if p.complexity_score >= 7 or p.requires_ai
        ]
        notes = (
            f"Deterministic plan: complexity {complexity['overall']}/10, "
            f"{complexity['ai_required_processes']} AI-assisted process(es)."
        )
        if complexity["overall"] >= 7:
            notes += " Recommend manual review before production deploy."

        return {
            "architecture_style": style,
            "mule_apps": [ir.solution.name],
            "high_risk_items": high_risk,
            "ai_required_processes": [
                p.process_id for p in ir.get_ai_required_processes()
            ],
            "notes": notes,
        }

    def _build_task_graph(
        self,
        ir: IntermediateRepresentation,
        proposal: Dict[str, Any],
        opts: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        tasks: List[Dict[str, Any]] = []

        tasks.append({
            "task_id": "gen_global_config",
            "name": "Generate global config",
            "fn": None,
            "dependencies": [],
            "metadata": {"artifact_type": "global_config"},
        })

        if ir.generation_hints.generate_api_spec and ir.services:
            tasks.append({
                "task_id": "gen_api_spec",
                "name": "Generate API contract (RAML/OpenAPI)",
                "fn": None,
                "dependencies": [],
                "metadata": {"artifact_type": "api_spec"},
            })

        for proc in ir.processes:
            if proc.is_test:
                continue
            tid = f"gen_flow_{proc.process_id}"
            tasks.append({
                "task_id": tid,
                "name": f"Generate flow: {proc.name}",
                "fn": None,
                "dependencies": ["gen_global_config"],
                "metadata": {
                    "artifact_type": "flow",
                    "process_id": proc.process_id,
                    "requires_ai": proc.requires_ai,
                },
            })

        for xf in ir.transformations:
            proc_dep = (
                f"gen_flow_{xf.process_id}"
                if xf.process_id
                else "gen_global_config"
            )
            dep_ids = [proc_dep] if any(t["task_id"] == proc_dep for t in tasks) else []
            tasks.append({
                "task_id": f"gen_dw_{xf.transform_id}",
                "name": f"Generate transform: {xf.name}",
                "fn": None,
                "dependencies": dep_ids,
                "metadata": {
                    "artifact_type": "dataweave",
                    "transform_id": xf.transform_id,
                    "requires_ai": xf.requires_ai,
                },
            })

        if ir.generation_hints.generate_tests:
            flow_task_ids = [
                t["task_id"]
                for t in tasks
                if t["metadata"].get("artifact_type") == "flow"
            ]
            tasks.append({
                "task_id": "gen_tests",
                "name": "Generate MUnit / test suite",
                "fn": None,
                "dependencies": flow_task_ids,
                "metadata": {"artifact_type": "test"},
            })

        all_gen = [t["task_id"] for t in tasks]
        tasks.append({
            "task_id": "gen_pom",
            "name": "Generate POM / build file",
            "fn": None,
            "dependencies": all_gen,
            "metadata": {"artifact_type": "pom"},
        })

        return tasks

    def _summarise(
        self,
        ir: IntermediateRepresentation,
        complexity: Dict[str, Any],
        proposal: Dict[str, Any],
    ) -> str:
        return (
            f"Solution: {ir.solution.name} | "
            f"Processes: {len(ir.processes)} | "
            f"Transforms: {len(ir.transformations)} | "
            f"Complexity: {complexity['overall']}/10 | "
            f"Architecture: {proposal.get('architecture_style', 'unknown')} | "
            f"AI-required: {complexity['ai_required_processes']} processes"
        )
