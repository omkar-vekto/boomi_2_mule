"""
Stage 4 — Task-based migration workflow (DAG executor).

Planner task_specs → WorkflowEngine DAG → per task via MigrationTaskExecutor.
Stage 5 LangGraph path: see langgraph_runner.py and workflow_factory.py.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext, GenerationResult
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.agents.generator_agent import GeneratorAgent
from boomi_mule_converter.ir.schema import IntermediateRepresentation
from boomi_mule_converter.workflow.task_executor import MigrationTaskExecutor
from boomi_mule_converter.workflow.workflow_engine import WorkflowEngine

logger = logging.getLogger("boomi.mule.workflow")


class MigrationWorkflowRunner:
    """
    Executes migration generation from Planner task_specs with per-artifact QA.
    """

    def __init__(
        self,
        plugin: Any,
        validator: Optional[ArtifactValidator] = None,
        fixer: Optional[FixerAgent] = None,
        max_workers: int = 4,
        per_task_validation: bool = True,
    ):
        self.plugin = plugin
        self.validator = validator or ArtifactValidator()
        self.fixer = fixer
        self.max_workers = max_workers
        self.per_task_validation = per_task_validation
        self._engine = WorkflowEngine(max_workers=max_workers)
        self._executor = MigrationTaskExecutor(
            plugin=plugin,
            validator=self.validator,
            fixer=fixer,
            per_task_validation=per_task_validation,
        )

    @property
    def generator(self) -> GeneratorAgent:
        return self.plugin._generator

    def run(
        self,
        ir: IntermediateRepresentation,
        context: GenerationContext,
        plan: Optional[Dict[str, Any]] = None,
        on_event: Optional[Callable[[str, GeneratedArtifact, Dict], None]] = None,
    ) -> GenerationResult:
        if plan and plan.get("task_specs"):
            return self._run_planned(ir, context, plan, on_event)
        return self._run_sequential(ir, context, on_event)

    def _run_planned(
        self,
        ir: IntermediateRepresentation,
        context: GenerationContext,
        plan: Dict[str, Any],
        on_event: Optional[Callable],
    ) -> GenerationResult:
        app_name = self._app_name(ir)
        wf_ctx: Dict[str, Any] = {
            "ir": ir,
            "app_name": app_name,
            "artifacts": [],
            "errors": [],
            "warnings": [],
            "on_event": on_event,
        }

        specs = self._bind_task_handlers(plan["task_specs"], wf_ctx)
        tasks = self._engine.build_dag(specs)
        self._engine.execute_sync(tasks, wf_ctx)

        summary = self._engine.summary(tasks)
        logger.info(
            "[WORKFLOW] DAG complete: %s/%s tasks, %s artifacts",
            summary["completed"],
            summary["total"],
            len(wf_ctx["artifacts"]),
        )
        return self._build_result(wf_ctx, workflow_summary=summary)

    def _run_sequential(
        self,
        ir: IntermediateRepresentation,
        context: GenerationContext,
        on_event: Optional[Callable],
    ) -> GenerationResult:
        from boomi_mule_converter.agents.planner_agent import PlannerAgent

        plan = PlannerAgent().plan(ir)
        return self._run_planned(ir, context, plan, on_event)

    def _bind_task_handlers(
        self,
        task_specs: List[Dict[str, Any]],
        wf_ctx: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        bound = []
        for spec in task_specs:
            tid = spec["task_id"]
            meta = spec.get("metadata", {})
            atype = meta.get("artifact_type", "")

            fn = None
            if tid in (
                "gen_global_config",
                "gen_api_spec",
                "gen_pom",
                "gen_tests",
            ) or atype in ("flow", "dataweave") or tid.startswith(("gen_flow_", "gen_dw_")):
                fn = (lambda s: lambda c: self._run_task(c, s))(spec)

            if fn is None:
                logger.warning("[WORKFLOW] No handler for task %s — skipping", tid)
                continue

            bound.append({
                "task_id": tid,
                "name": spec.get("name", tid),
                "dependencies": spec.get("dependencies", []),
                "metadata": meta,
                "fn": fn,
            })
        return bound

    def _run_task(self, wf_ctx: Dict[str, Any], spec: Dict[str, Any]) -> None:
        ir = wf_ctx["ir"]
        arts, errs, warns = self._executor.execute(
            spec,
            ir,
            wf_ctx["app_name"],
            on_event=wf_ctx.get("on_event"),
        )
        wf_ctx["artifacts"].extend(arts)
        wf_ctx["errors"].extend(errs)
        wf_ctx["warnings"].extend(warns)

    def _build_result(
        self,
        wf_ctx: Dict[str, Any],
        workflow_summary: Optional[Dict] = None,
    ) -> GenerationResult:
        artifacts: List[GeneratedArtifact] = wf_ctx["artifacts"]
        confidences = [a.confidence for a in artifacts if a.confidence > 0]
        overall = sum(confidences) / len(confidences) if confidences else 0.5
        result = GenerationResult(
            artifacts=artifacts,
            errors=wf_ctx["errors"],
            warnings=wf_ctx["warnings"],
            overall_confidence=round(overall, 3),
        )
        if workflow_summary:
            result._workflow_summary = {**workflow_summary, "engine": "dag"}  # type: ignore[attr-defined]
        return result

    @staticmethod
    def _app_name(ir: IntermediateRepresentation) -> str:
        return ir.solution.name.lower().replace(" ", "-").replace("_", "-")
