"""
Select migration workflow engine: LangGraph (Stage 5) or DAG executor (Stage 4).
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Protocol

from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext, GenerationResult
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.ir.schema import IntermediateRepresentation
from boomi_mule_converter.workflow.migration_graph import langgraph_available
from boomi_mule_converter.services.platform_config import workflow_settings

logger = logging.getLogger("boomi.mule.workflow")


class MigrationRunner(Protocol):
    def run(
        self,
        ir: IntermediateRepresentation,
        context: GenerationContext,
        plan: Optional[dict] = None,
        on_event=None,
    ) -> GenerationResult: ...


def create_migration_runner(
    plugin: Any,
    validator: Optional[ArtifactValidator] = None,
    fixer: Optional[FixerAgent] = None,
    max_workers: int = 4,
    per_task_validation: bool = True,
    engine: Optional[str] = None,
) -> MigrationRunner:
    """
    Factory: ``engine`` from arg, context.options['workflow_engine'], or platform_settings.json.
    Falls back to DAG if LangGraph unavailable.
    """
    wf = workflow_settings()
    chosen = (engine or wf.get("engine", "langgraph")).lower()

    if chosen == "langgraph" and langgraph_available():
        from boomi_mule_converter.workflow.langgraph_runner import LangGraphMigrationRunner

        logger.info("[WORKFLOW] Using LangGraph engine (Stage 5)")
        return LangGraphMigrationRunner(
            plugin=plugin,
            validator=validator,
            fixer=fixer,
            per_task_validation=per_task_validation,
        )

    if chosen == "langgraph" and not langgraph_available():
        logger.warning("[WORKFLOW] LangGraph not installed — falling back to DAG engine")

    from boomi_mule_converter.workflow.migration_workflow import MigrationWorkflowRunner

    logger.info("[WORKFLOW] Using DAG engine (Stage 4)")
    return MigrationWorkflowRunner(
        plugin=plugin,
        validator=validator,
        fixer=fixer,
        max_workers=max_workers,
        per_task_validation=per_task_validation,
    )
