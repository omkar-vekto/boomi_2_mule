"""
Dell Boomi → Mule 4 — MuleSoft Target Plugin (Boomi-optimized)
Generates complete MuleSoft 4.x projects from the canonical IR.
Enhanced for Boomi source patterns (Groovy maps, atom queues, process properties).

Artifact generation strategy:
  DETERMINISTIC (always):
    - pom.xml              — registry-driven connector deps
    - global-config.xml    — protocol-map from IR endpoints
    - mule-artifact.json   — fixed metadata
    - properties files     — key extraction from IR endpoints
    - RAML (structure)     — built from IR ServiceModel
    - MUnit (happy path)   — template per ProcessModel

  LLM (via GeneratorAgent → Gemini, Generator tasks only):
    - DataWeave transforms — Groovy/map → DW
    - Complex flow XML     — when complexity_score ≥ 7

  RAML / docs (deterministic — no LLM in Stage 1):
    - RAML structure       — from IR graph
    - Documentation        — migration notes
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("boomi.mule.mule.boomi")

try:
    from boomi_mule_converter.agents.base_plugin import (
        TargetGeneratorPlugin, GeneratedArtifact, GenerationResult, GenerationContext
    )
    from boomi_mule_converter.ir.schema import (
        IntermediateRepresentation, ProcessModel, TransformationModel,
        EndpointModel, ServiceModel, Protocol, TriggerType, TransformType,
    )
except ImportError:
    TargetGeneratorPlugin = object

from boomi_mule_converter.agents.generator_agent import GeneratorAgent
from boomi_mule_converter.targets.mulesoft.generators.dataweave_generator import DataWeaveGenerator
from boomi_mule_converter.targets.mulesoft.generators.flow_generator import (
    GlobalConfigGenerator,
    MuleFlowGenerator,
    MUnitGenerator,
    PomGenerator,
    RAMLGenerator,
)


class MuleSoftBoomiPlugin(TargetGeneratorPlugin):
    """
    MuleSoft 4.x target generator optimized for Boomi migrations.
    """

    def __init__(self, model_router=None):
        self.router = model_router
        self._generator = GeneratorAgent(model_router=model_router)
        self._dw_gen = DataWeaveGenerator(llm_gateway=self._generator)
        self._flow_gen = MuleFlowGenerator(llm_gateway=self._generator)
        self._pom_gen = PomGenerator()
        self._cfg_gen = GlobalConfigGenerator()
        self._munit_gen = MUnitGenerator()
        self._raml_gen = RAMLGenerator(model_router=None)

    def set_model_router(self, router) -> None:
        """Inject shared router — all LLM flows through GeneratorAgent."""
        self.router = router
        self._generator.router = router
        self._dw_gen.llm_gateway = self._generator
        self._flow_gen.llm_gateway = self._generator
        self._dw_gen.router = None
        self._flow_gen.router = None

    @property
    def plugin_id(self) -> str:
        return "mulesoft"

    @property
    def supported_targets(self) -> List[str]:
        return ["mulesoft", "mule4", "mule"]

    def generate(
        self,
        ir: "IntermediateRepresentation",
        context: "GenerationContext",
    ) -> "GenerationResult":
        """
        Stage 4: delegate to MigrationWorkflowRunner (planned DAG or sequential).
        Pass ``plan``, ``fixer``, and ``validator`` via ``context.options``.
        """
        from boomi_mule_converter.workflow.workflow_factory import create_migration_runner

        opts = context.options or {}
        logger.info("[MULE PLUGIN] Generating artifacts for: %s", ir.solution.name)

        runner = create_migration_runner(
            plugin=self,
            validator=opts.get("validator"),
            fixer=opts.get("fixer"),
            max_workers=int(opts.get("max_workers", 4)),
            per_task_validation=opts.get("per_task_validation", True),
            engine=opts.get("workflow_engine"),
        )
        return runner.run(
            ir,
            context,
            plan=opts.get("plan"),
            on_event=opts.get("on_event"),
        )

    def get_artifact_manifest(
        self, ir: "IntermediateRepresentation"
    ) -> List[Dict[str, str]]:
        """Return expected artifact list before generation (for planning)."""
        manifest = [
            {"type": "pom",          "path": "pom.xml"},
            {"type": "artifact_json","path": "mule-artifact.json"},
            {"type": "global_config","path": "src/main/mule/common/global-config.xml"},
            {"type": "error_handler","path": "src/main/mule/common/global-error-handler.xml"},
        ]
        for env in ["dev", "qa", "uat", "prod"]:
            manifest.append({"type": "properties", "path": f"src/main/resources/config/{env}.yaml"})
        if ir.services:
            manifest.append({"type": "api_spec", "path": "src/main/resources/api/api.raml"})
        for xf in ir.transformations:
            safe = xf.name.lower().replace(" ", "-")
            manifest.append({"type": "dataweave", "path": f"src/main/resources/dwl/{safe}.dwl"})
        for proc in ir.processes:
            if not proc.is_test:
                safe = proc.name.lower().replace(" ", "-")
                manifest.append({"type": "flow",  "path": f"src/main/mule/{safe}.xml"})
                manifest.append({"type": "munit", "path": f"src/test/munit/{safe}-test.xml"})
        return manifest

    # ── Private generators ────────────────────────────────────────────────────

    def _gen_artifact_json(self, app_name: str, ir) -> "GeneratedArtifact":
        import json
        content = json.dumps({
            "minMuleVersion": "4.6.0",
            "name":           app_name,
            "configs":        ["src/main/mule/common/global-config.xml"],
            "secureProperties": [],
            "redeploymentEnabled": True,
            "requiredProduct": "MULE_EE",
        }, indent=2)
        return GeneratedArtifact(
            artifact_id=f"{app_name}_artifact_json",
            artifact_type="artifact_json",
            file_path="mule-artifact.json",
            content=content,
            confidence=1.0,
            ai_generated=False,
        )

    def _gen_properties(self, ir, env: str, app_name: str) -> "GeneratedArtifact":
        lines = [
            f"# {env.upper()} environment properties",
            f"# Generated by Dell Boomi-to-Mule accelerator",
            "",
            "http:",
            "  port: \"8081\"",
            "  timeout: \"30000\"",
            "",
        ]
        for ep in ir.endpoints:
            safe = ep.name.lower().replace(" ", "_")
            proto = ep.protocol.value if hasattr(ep.protocol, "value") else str(ep.protocol)
            lines.append(f"# {ep.name} connection ({proto})")
            if ep.host_property:
                lines.append(f"{ep.host_property}: \"TBD_{env.upper()}\"")
            if ep.port_property:
                lines.append(f"{ep.port_property}: \"TBD\"")
            if ep.path:
                lines.append(f"{safe}.path: \"{ep.path}\"")
            lines.append("")

        content = "\n".join(lines)
        return GeneratedArtifact(
            artifact_id=f"{app_name}_props_{env}",
            artifact_type="properties",
            file_path=f"src/main/resources/config/{env}.yaml",
            content=content,
            confidence=1.0,
            ai_generated=False,
        )

    def _gen_dataweave(self, xf: "TransformationModel", app_name: str) -> "GeneratedArtifact":
        """Delegates to GeneratorAgent (single LLM entry for DataWeave)."""
        return self._generator.generate_boomi_dataweave(xf, app_name)

    def _gen_error_handler(self, app_name: str) -> "GeneratedArtifact":
        content = f"""<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns="http://www.mulesoft.org/schema/mule/core"
      xmlns:doc="http://www.mulesoft.org/schema/mule/documentation"
      xmlns:ee="http://www.mulesoft.org/schema/mule/ee/core"
      xsi:schemaLocation="http://www.mulesoft.org/schema/mule/core
        http://www.mulesoft.org/schema/mule/core/current/mule.xsd
        http://www.mulesoft.org/schema/mule/ee/core
        http://www.mulesoft.org/schema/mule/ee/core/current/mule-ee.xsd"
      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">

    <!-- Global Error Handler — generated by Dell Boomi-to-Mule accelerator -->
    <flow name="globalErrorHandler" doc:id="global-error-handler">
        <error-handler>
            <on-error-continue enableNotifications="true" logException="true"
                               type="APIKIT:BAD_REQUEST" doc:name="Bad Request" doc:id="bad-request">
                <ee:transform doc:name="Set_Error_400" doc:id="set-error-400">
                    <ee:message>
                        <ee:set-payload resource="dwl/common/set-error-response-payload.dwl"/>
                    </ee:message>
                    <ee:variables>
                        <ee:set-variable variableName="httpStatus">400</ee:set-variable>
                    </ee:variables>
                </ee:transform>
            </on-error-continue>
            <on-error-continue enableNotifications="true" logException="true"
                               type="APIKIT:NOT_FOUND" doc:name="Not Found" doc:id="not-found">
                <ee:transform doc:name="Set_Error_404" doc:id="set-error-404">
                    <ee:message>
                        <ee:set-payload resource="dwl/common/set-error-response-payload.dwl"/>
                    </ee:message>
                    <ee:variables>
                        <ee:set-variable variableName="httpStatus">404</ee:set-variable>
                    </ee:variables>
                </ee:transform>
            </on-error-continue>
            <on-error-continue enableNotifications="true" logException="true"
                               type="ANY" doc:name="Any Error" doc:id="any-error">
                <ee:transform doc:name="Set_Error_500" doc:id="set-error-500">
                    <ee:message>
                        <ee:set-payload resource="dwl/common/set-error-response-payload.dwl"/>
                    </ee:message>
                    <ee:variables>
                        <ee:set-variable variableName="httpStatus">500</ee:set-variable>
                    </ee:variables>
                </ee:transform>
            </on-error-continue>
        </error-handler>
    </flow>

</mule>"""
        return GeneratedArtifact(
            artifact_id=f"{app_name}_error_handler",
            artifact_type="error_handler",
            file_path="src/main/mule/common/global-error-handler.xml",
            content=content,
            confidence=1.0,
            ai_generated=False,
        )
