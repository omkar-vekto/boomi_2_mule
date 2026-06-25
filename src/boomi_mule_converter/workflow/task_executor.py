"""
Shared artifact task execution for Stage 4 DAG and Stage 5 LangGraph.

Keeps generate → validate → fix logic in one place (DRY, testable).
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.agents.generator_agent import GeneratorAgent
from boomi_mule_converter.ir.schema import IntermediateRepresentation
from boomi_mule_converter.workflow.artifact_pipeline import validate_and_fix_one

logger = logging.getLogger("boomi.mule.tasks")


class MigrationTaskExecutor:
    """Executes a single planner task_spec (generate + optional validate/fix)."""

    def __init__(
        self,
        plugin: Any,
        validator: Optional[ArtifactValidator] = None,
        fixer: Optional[FixerAgent] = None,
        per_task_validation: bool = True,
    ):
        self.plugin = plugin
        self.validator = validator or ArtifactValidator()
        self.fixer = fixer
        self.per_task_validation = per_task_validation

    @property
    def generator(self) -> GeneratorAgent:
        return self.plugin._generator

    def execute(
        self,
        spec: Dict[str, Any],
        ir: IntermediateRepresentation,
        app_name: str,
        on_event: Optional[Callable] = None,
        *,
        run_inline_validation: bool = True,
    ) -> tuple[List[GeneratedArtifact], List[str], List[str]]:
        """
        Run one task. Returns (artifacts, errors, warnings).
        """
        tid = spec["task_id"]
        meta = spec.get("metadata", {})
        atype = meta.get("artifact_type", "")
        errors: List[str] = []
        warnings: List[str] = []
        arts: List[GeneratedArtifact] = []

        try:
            if tid == "gen_global_config":
                arts.append(self.plugin._cfg_gen.generate(ir, app_name))
            elif tid == "gen_api_spec":
                if ir.generation_hints.generate_api_spec and ir.services:
                    arts.append(self.plugin._raml_gen.generate(ir, app_name))
            elif tid == "gen_pom":
                arts.extend(self._pom_bundle(ir, app_name))
            elif tid == "gen_tests":
                arts.extend(self._test_artifacts(ir, app_name, warnings))
            elif atype == "flow" or tid.startswith("gen_flow_"):
                art = self._flow_artifact(ir, spec, app_name)
                if art:
                    arts.append(art)
            elif atype == "dataweave" or tid.startswith("gen_dw_"):
                art = self._dw_artifact(ir, spec, app_name)
                if art:
                    arts.append(art)
            else:
                logger.warning("[TASK] No handler for %s", tid)
                return [], errors, warnings
        except Exception as e:
            errors.append(f"{tid}: {e}")
            return [], errors, warnings

        if not arts:
            return [], errors, warnings

        committed: List[GeneratedArtifact] = []
        for art in arts:
            if run_inline_validation and self.per_task_validation:
                committed.append(self._commit_one(art, on_event, warnings))
            else:
                if on_event:
                    on_event("artifact_ready", art, {"type": art.artifact_type})
                committed.append(art)
        return committed, errors, warnings

    def _commit_one(
        self,
        art: GeneratedArtifact,
        on_event: Optional[Callable],
        warnings: List[str],
    ) -> GeneratedArtifact:
        if self.per_task_validation:
            art, _stats, warns = validate_and_fix_one(
                art,
                validator=self.validator,
                fixer=self.fixer,
                on_event=on_event,
            )
            art.metadata["validated_in_workflow"] = True
            warnings.extend(warns)
        if on_event:
            on_event("artifact_ready", art, {"type": art.artifact_type})
        return art

    def _pom_bundle(
        self, ir: IntermediateRepresentation, app_name: str
    ) -> List[GeneratedArtifact]:
        out = [self.plugin._pom_gen.generate(ir, app_name)]
        out.append(self.plugin._gen_artifact_json(app_name, ir))
        out.append(self.plugin._gen_error_handler(app_name))
        for env in ("dev", "qa", "uat", "prod"):
            out.append(self.plugin._gen_properties(ir, env, app_name))
        return out

    def _test_artifacts(
        self,
        ir: IntermediateRepresentation,
        app_name: str,
        warnings: List[str],
    ) -> List[GeneratedArtifact]:
        if not ir.generation_hints.generate_tests:
            return []
        out: List[GeneratedArtifact] = []
        for proc in ir.processes:
            if proc.is_test or proc.is_subflow:
                continue
            try:
                out.append(self.plugin._munit_gen.generate(proc, app_name))
            except Exception as e:
                warnings.append(f"MUnit {proc.name}: {e}")
        return out

    def _flow_artifact(
        self,
        ir: IntermediateRepresentation,
        spec: Dict[str, Any],
        app_name: str,
    ) -> Optional[GeneratedArtifact]:
        pid = spec["metadata"].get("process_id")
        proc = next((p for p in ir.processes if p.process_id == pid), None)
        if not proc or proc.is_test:
            return None
        return self.generator.generate_boomi_flow(proc, ir, app_name)

    def _dw_artifact(
        self,
        ir: IntermediateRepresentation,
        spec: Dict[str, Any],
        app_name: str,
    ) -> Optional[GeneratedArtifact]:
        tid = spec["metadata"].get("transform_id")
        xf = next((x for x in ir.transformations if x.transform_id == tid), None)
        if not xf:
            return None
        return self.generator.generate_boomi_dataweave(xf, app_name)


def topological_task_order(task_specs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Kahn sort on task_id / dependencies — stable, cycle-safe fallback."""
    by_id = {t["task_id"]: t for t in task_specs}
    ids = list(by_id.keys())
    deps = {tid: [d for d in by_id[tid].get("dependencies", []) if d in by_id] for tid in ids}
    in_deg = {tid: 0 for tid in ids}
    for tid in ids:
        for d in deps[tid]:
            in_deg[tid] += 1
    queue = [tid for tid in ids if in_deg[tid] == 0]
    ordered: List[str] = []
    while queue:
        queue.sort()
        tid = queue.pop(0)
        ordered.append(tid)
        for other in ids:
            if tid in deps[other]:
                in_deg[other] -= 1
                if in_deg[other] == 0:
                    queue.append(other)
    if len(ordered) != len(ids):
        logger.warning("[TASK] Cycle in task graph — using declaration order")
        return task_specs
    return [by_id[tid] for tid in ordered]
