"""
Stage 5 — LangGraph migration runner (same contract as MigrationWorkflowRunner).
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Dict, List, Optional

from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.agents.base_plugin import (
    GeneratedArtifact,
    GenerationContext,
    GenerationResult,
)
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.ir.schema import IntermediateRepresentation
from boomi_mule_converter.workflow.graph_state import MigrationGraphState
from boomi_mule_converter.workflow.migration_graph import build_migration_graph, langgraph_available
from boomi_mule_converter.services.platform_config import workflow_settings
from boomi_mule_converter.workflow.task_executor import MigrationTaskExecutor

logger = logging.getLogger("boomi.mule.langgraph")


class LangGraphMigrationRunner:
    """
    Executes develop-phase generation as an explicit LangGraph state machine.

    Planner → Design (risk) → [per task: Generate → Validate → Fix*] → Finalize
    """

    def __init__(
        self,
        plugin: Any,
        validator: Optional[ArtifactValidator] = None,
        fixer: Optional[FixerAgent] = None,
        per_task_validation: bool = True,
        checkpoint_backend: Optional[str] = None,
        checkpoint_path: Optional[str] = None,
        interrupt_before_fix: Optional[bool] = None,
        max_graph_steps: Optional[int] = None,
    ):
        if not langgraph_available():
            raise RuntimeError("LangGraph is required for LangGraphMigrationRunner")

        wf = workflow_settings()
        self.plugin = plugin
        self.validator = validator or ArtifactValidator()
        self.fixer = fixer
        self.per_task_validation = per_task_validation
        self.executor = MigrationTaskExecutor(
            plugin=plugin,
            validator=self.validator,
            fixer=fixer,
            per_task_validation=False,  # graph runs validate/fix nodes explicitly
        )
        self._graph = build_migration_graph(
            checkpoint_backend=checkpoint_backend or wf.get("checkpoint_backend", "memory"),
            checkpoint_path=checkpoint_path,
            interrupt_before_fix=(
                interrupt_before_fix
                if interrupt_before_fix is not None
                else wf.get("interrupt_before_fix", False)
            ),
        )
        self._max_steps = max_graph_steps or int(wf.get("max_graph_steps", 500))

    def run(
        self,
        ir: IntermediateRepresentation,
        context: GenerationContext,
        plan: Optional[Dict[str, Any]] = None,
        on_event: Optional[Callable[[str, GeneratedArtifact, Dict], None]] = None,
        thread_id: Optional[str] = None,
    ) -> GenerationResult:
        app_name = ir.solution.name.lower().replace(" ", "-").replace("_", "-")
        opts = context.options or {}
        max_fix = int(opts.get("max_fix_attempts", getattr(self.fixer, "max_attempts", 3)))

        if not plan or not plan.get("task_specs"):
            from boomi_mule_converter.agents.planner_agent import PlannerAgent

            plan = PlannerAgent().plan(ir)

        initial: MigrationGraphState = {
            "ir": ir.model_dump(mode="json"),
            "plan": plan,
            "app_name": app_name,
            "context_options": {
                "has_fixer": bool(self.fixer and getattr(self.fixer, "router", None)),
                **{k: v for k, v in opts.items() if isinstance(v, (str, int, float, bool))},
            },
            "artifacts": [],
            "errors": [],
            "warnings": [],
            "trace": [],
            "completed_task_ids": [],
            "fix_attempts": 0,
            "max_fix_attempts": max_fix,
            "status": "running",
            "workflow_metadata": {"engine": "langgraph"},
        }

        run_config = {
            "configurable": {
                "thread_id": thread_id or opts.get("thread_id") or str(uuid.uuid4()),
                "executor": self.executor,
                "on_event": on_event,
            },
            "recursion_limit": self._max_steps,
        }

        logger.info(
            "[LANGGRAPH] Starting migration graph thread=%s tasks=%s",
            run_config["configurable"]["thread_id"],
            len(plan.get("task_specs", [])),
        )

        final = self._graph.invoke(initial, config=run_config)

        return self._to_generation_result(final, plan)

    def resume_after_interrupt(
        self,
        thread_id: str,
        approval: bool = True,
    ) -> GenerationResult:
        """Resume a run paused at the Fixer node (human-in-the-loop)."""
        if not approval:
            logger.info("[LANGGRAPH] Human rejected fix — skipping resume")
            return GenerationResult(artifacts=[], errors=["fix rejected by reviewer"], warnings=[])

        config = {"configurable": {"thread_id": thread_id}}
        final = self._graph.invoke(None, config=config)
        return self._to_generation_result(final, final.get("plan", {}))

    @staticmethod
    def _to_generation_result(
        state: Dict[str, Any],
        plan: Dict[str, Any],
    ) -> GenerationResult:
        artifacts: List[GeneratedArtifact] = []
        for raw in state.get("artifacts") or []:
            try:
                artifacts.append(GeneratedArtifact(**raw))
            except Exception:
                logger.warning("[LANGGRAPH] Could not hydrate artifact: %s", raw.get("artifact_id"))

        confidences = [a.confidence for a in artifacts if a.confidence > 0]
        overall = sum(confidences) / len(confidences) if confidences else 0.5

        result = GenerationResult(
            artifacts=artifacts,
            errors=list(state.get("errors") or []),
            warnings=list(state.get("warnings") or []),
            overall_confidence=round(overall, 3),
        )
        result._workflow_summary = {  # type: ignore[attr-defined]
            "engine": "langgraph",
            "tasks_planned": len(plan.get("task_specs", [])),
            "tasks_completed": len(state.get("completed_task_ids") or []),
            "trace_events": len(state.get("trace") or []),
            "metadata": state.get("workflow_metadata") or {},
        }
        result._graph_trace = state.get("trace")  # type: ignore[attr-defined]
        return result
