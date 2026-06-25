"""
Dell Boomi → Mule 4 — Migration Coordinator
Top-level orchestrator: detect → unpack → parse → IR → plan → generate → validate → govern → package
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import logging

from boomi_mule_converter.branding import DEFAULT_OUTPUT_ROOT, LOG_ROOT

logger = logging.getLogger(LOG_ROOT)

from boomi_mule_converter.ir.schema import IntermediateRepresentation, MigrationMode
from boomi_mule_converter.ir.validator import IRValidator
from boomi_mule_converter.agents.base_plugin import (
    SourceAdapterPlugin,
    TargetGeneratorPlugin,
    GenerationContext,
    GeneratedArtifact,
    GenerationResult,
)
from boomi_mule_converter.agents.planner_agent import PlannerAgent
from boomi_mule_converter.agents.risk_analyst_agent import RiskAnalystAgent
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.governance.phase_manager import PhaseManager
from boomi_mule_converter.services.platform_config import workflow_settings
from boomi_mule_converter.workflow.job_manager import Job, JobManager, JobStatus
from boomi_mule_converter.llm.model_router import LLMModelRouter


class BoomiMuleCoordinator:
    """
    Central coordinator for Dell Boomi → Mule 4 migrations.
    Deterministic planner/design/validate; LLM only via Generator + Fixer.
    """

    def __init__(
        self,
        job_manager: JobManager,
        source_plugins: List[SourceAdapterPlugin],
        target_plugins: Dict[str, TargetGeneratorPlugin],
        model_router: Optional[LLMModelRouter] = None,
        llm_config_path: Optional[str] = None,
        output_root: Path = Path("output"),
        max_fix_attempts: int = 3,
        max_parallel_workers: int = 4,
    ):
        self.job_mgr = job_manager
        self.source_plugins = source_plugins
        self.target_plugins = target_plugins
        self.output_root = Path(output_root)
        self.max_fix_attempts = max_fix_attempts
        self.max_parallel_workers = max_parallel_workers

        self.model_router = model_router or LLMModelRouter.from_env()

        self.planner = PlannerAgent()
        self.risk_analyst = RiskAnalystAgent()
        self.artifact_validator = ArtifactValidator()
        self.fixer = FixerAgent(
            model_router=self.model_router,
            max_attempts=max_fix_attempts,
        )
        self.ir_validator = IRValidator()

        self._bind_router_to_target_plugins()

    def _bind_router_to_target_plugins(self) -> None:
        for plugin in self.target_plugins.values():
            if hasattr(plugin, "set_model_router"):
                plugin.set_model_router(self.model_router)

    # ── Public entry points ────────────────────────────────────────────────────

    def run_brownfield(
        self,
        source_package: Path,
        solution_name: str,
        target_runtime: str = "mulesoft",
        options: Dict[str, Any] = None,
    ) -> Dict[str, Any]:
        job = self.job_mgr.create(
            name=solution_name,
            mode="brownfield",
            target_runtime=target_runtime,
            options=options or {},
        )
        job.status = JobStatus.RUNNING
        self.job_mgr.save(job)

        try:
            ir = self._phase_analysis(job, source_package, solution_name)
            plan = self._phase_design(job, ir)
            result = self._phase_develop(job, ir, plan, target_runtime)
            delivery = self._phase_deploy(job, ir, result, solution_name)

            job.status = JobStatus.COMPLETED
            self.job_mgr.save(job)
            return {"job_id": job.job_id, "status": "completed", **delivery}

        except Exception as e:
            job.status = JobStatus.FAILED
            job.log("coordinator", f"Pipeline failed: {e}")
            self.job_mgr.save(job)
            logger.exception("[COORDINATOR] Pipeline failed for job %s", job.job_id)
            raise

    def run_greenfield(
        self,
        ir_document: Dict[str, Any],
        target_runtime: str = "mulesoft",
        options: Dict[str, Any] = None,
    ) -> Dict[str, Any]:
        ir = IntermediateRepresentation(**ir_document)
        ir.provenance.migration_mode = MigrationMode.GREENFIELD
        solution_name = ir.solution.name

        job = self.job_mgr.create(
            name=solution_name,
            mode="greenfield",
            target_runtime=target_runtime,
            options=options or {},
        )
        job.status = JobStatus.RUNNING
        self.job_mgr.save(job)

        try:
            plan = self._phase_design(job, ir)
            result = self._phase_develop(job, ir, plan, target_runtime)
            delivery = self._phase_deploy(job, ir, result, solution_name)
            job.status = JobStatus.COMPLETED
            self.job_mgr.save(job)
            return {"job_id": job.job_id, "status": "completed", **delivery}
        except Exception as e:
            job.status = JobStatus.FAILED
            self.job_mgr.save(job)
            raise

    def run_hybrid(
        self,
        source_package: Path,
        ir_overrides: Dict[str, Any],
        solution_name: str,
        target_runtime: str = "mulesoft",
        options: Dict[str, Any] = None,
    ) -> Dict[str, Any]:
        job = self.job_mgr.create(
            name=solution_name,
            mode="hybrid",
            target_runtime=target_runtime,
            options=options or {},
        )
        job.status = JobStatus.RUNNING
        self.job_mgr.save(job)

        ir = self._phase_analysis(job, source_package, solution_name)
        ir_dict = ir.to_dict()
        ir_dict.update(ir_overrides)
        ir = IntermediateRepresentation(**ir_dict)
        ir.provenance.migration_mode = MigrationMode.HYBRID
        ir.provenance.enrichment_history.append({
            "action": "hybrid_override",
            "timestamp": time.time(),
            "fields": list(ir_overrides.keys()),
        })

        plan = self._phase_design(job, ir)
        result = self._phase_develop(job, ir, plan, target_runtime)
        delivery = self._phase_deploy(job, ir, result, solution_name)
        job.status = JobStatus.COMPLETED
        self.job_mgr.save(job)
        return {"job_id": job.job_id, "status": "completed", **delivery}

    # ── Internal phase handlers ────────────────────────────────────────────────

    def _phase_analysis(
        self,
        job: Job,
        source_package: Path,
        solution_name: str,
    ) -> IntermediateRepresentation:
        ph = job.phases["analysis"]
        ph.start()
        job.log("coordinator", "Starting analysis phase", {"source": str(source_package)})
        self.job_mgr.save(job)

        plugin = self._detect_plugin(source_package)
        if not plugin:
            raise ValueError(f"No source plugin found for: {source_package}")
        logger.info("[ANALYSIS] Using plugin: %s", plugin.plugin_name)

        workspace = self.output_root / job.job_id / "workspace"
        unpacked = plugin.unpack(source_package, workspace)
        job.log("analysis", f"Unpacked {len(unpacked.file_inventory)} files")

        raw = plugin.parse(unpacked)
        job.log("analysis", f"Parsed source type: {raw.get('source_type')}")

        ir = plugin.emit_ir(raw, solution_name)
        ir.governance.migration_id = job.job_id
        logger.info(
            "[ANALYSIS] IR emitted: %s processes, %s transforms",
            len(ir.processes),
            len(ir.transformations),
        )

        val_result = self.ir_validator.validate(ir)
        if not val_result.valid:
            logger.warning("[ANALYSIS] IR validation issues: %s", val_result.errors)

        ir_path = self.output_root / job.job_id / "ir.json"
        ir_path.parent.mkdir(parents=True, exist_ok=True)
        ir_path.write_text(json.dumps(ir.to_dict(), indent=2), encoding="utf-8")
        job.ir_path = str(ir_path)

        gov_dir = self.output_root / job.job_id
        PhaseManager(gov_dir).emit(
            "analysis",
            "analysis-report",
            {
                "migration_id": job.job_id,
                "source_technology": ir.provenance.source_technology,
                "processes": len(ir.processes),
                "transformations": len(ir.transformations),
                "endpoints": len(ir.endpoints),
                "services": len(ir.services),
                "overall_confidence": ir.compute_overall_confidence(),
                "ir_validation": {
                    "valid": val_result.valid,
                    "errors": val_result.errors,
                    "warnings": val_result.warnings,
                },
            },
            job.job_id,
        )

        ph.complete([str(ir_path)])
        self.job_mgr.save(job)
        return ir

    def _phase_design(
        self,
        job: Job,
        ir: IntermediateRepresentation,
    ) -> Dict[str, Any]:
        ph = job.phases["design"]
        ph.start()
        job.log("design", "Starting design phase (deterministic)")
        self.job_mgr.save(job)

        risk = self.risk_analyst.analyse(ir)
        ir.governance.manual_intervention_items = risk.get("manual_intervention_items", [])

        plan = self.planner.plan(ir)
        logger.info("[DESIGN] %s", plan["summary"])

        gov_dir = self.output_root / job.job_id
        phase_mgr = PhaseManager(gov_dir)
        phase_mgr.emit(
            "design",
            "architecture",
            {
                "architecture_proposal": plan["architecture_proposal"],
                "complexity": plan["complexity"],
                "risk_summary": risk.get("summary"),
                "overall_risk": risk.get("overall_risk"),
                "llm_used": False,
            },
            job.job_id,
        )
        phase_mgr.emit("design", "risk-report", risk, job.job_id)

        ph.complete()
        self.job_mgr.save(job)
        return plan

    def _phase_develop(
        self,
        job: Job,
        ir: IntermediateRepresentation,
        plan: Dict,
        target_runtime: str,
    ) -> GenerationResult:
        ph = job.phases["develop"]
        ph.start()
        job.log("develop", "Starting develop phase")
        self.job_mgr.save(job)

        target_plugin = self.target_plugins.get(target_runtime)
        if not target_plugin:
            raise ValueError(f"No target plugin for: {target_runtime}")

        ctx = GenerationContext(
            target_runtime=target_runtime,
            template_pack_id="mulesoft-default",
            architecture_style=plan["architecture_proposal"].get(
                "architecture_style", "lift_shift"
            ),
            options={
                "plan": plan,
                "fixer": self.fixer,
                "validator": self.artifact_validator,
                "max_workers": self.max_parallel_workers,
                "per_task_validation": True,
                "workflow_engine": workflow_settings().get("engine", "langgraph"),
                "max_fix_attempts": self.max_fix_attempts,
                "thread_id": job.job_id,
                "on_event": lambda ev, art, data: job.log(
                    "validate", f"{ev}: {art.file_path}", data
                ),
            },
        )

        result = target_plugin.generate(ir, ctx)
        logger.info(
            "[DEVELOP] Workflow generated %s artifacts, %s errors",
            len(result.artifacts),
            len(result.errors),
        )

        out_dir = self.output_root / job.job_id / "project"
        for art in result.artifacts:
            out_path = out_dir / art.file_path
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(art.content, encoding="utf-8")
        job.output_path = str(out_dir)

        gov_dir = self.output_root / job.job_id
        phase_mgr = PhaseManager(gov_dir)
        phase_mgr.emit_traceability_matrix(ir, result.artifacts, job.job_id)
        phase_mgr.emit_manual_intervention_report(ir, job.job_id)
        phase_mgr.emit(
            "develop",
            "artifact-manifest",
            {
                "total": len(result.artifacts),
                "by_type": self._count_by_type(result.artifacts),
                "errors": result.errors,
                "warnings": result.warnings,
                "overall_confidence": result.overall_confidence,
                "validation_fix_stats": getattr(result, "_fix_stats", {}),
                "workflow_summary": getattr(result, "_workflow_summary", {}),
            },
            job.job_id,
        )

        ph.complete([str(out_dir)])
        self.job_mgr.save(job)
        return result

    def _phase_deploy(
        self,
        job: Job,
        ir,
        result,
        solution_name: str,
    ) -> Dict[str, Any]:
        ph = job.phases["deploy"]
        ph.start()

        out_dir = Path(job.output_path)
        zip_path = self.output_root / job.job_id / f"{solution_name}.zip"
        shutil.make_archive(str(zip_path.with_suffix("")), "zip", out_dir)

        gov_dir = self.output_root / job.job_id
        scorecard = PhaseManager(gov_dir).emit_scorecard(ir, result, job.job_id)

        logger.info("[DEPLOY] Package: %s", zip_path)
        ph.complete([str(zip_path), scorecard.json_path])
        self.job_mgr.save(job)

        return {
            "output_project": str(out_dir),
            "zip_package": str(zip_path),
            "scorecard": scorecard.data,
            "governance_dir": str(gov_dir / "governance" / job.job_id),
        }

    def _detect_plugin(self, package_path: Path) -> Optional[SourceAdapterPlugin]:
        for plugin in self.source_plugins:
            try:
                if plugin.detect(package_path):
                    return plugin
            except Exception:
                pass
        return None

    def _count_by_type(self, artifacts) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for a in artifacts:
            counts[a.artifact_type] = counts.get(a.artifact_type, 0) + 1
        return counts

