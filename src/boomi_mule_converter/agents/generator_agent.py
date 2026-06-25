"""
Dell Boomi → Mule 4 — Generator Agent

Deterministic-first artifact generation; LLM only via LLMModelRouter (Generator tasks).
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import logging

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext
from boomi_mule_converter.ir.schema import (
    IntermediateRepresentation,
    ProcessModel,
    TransformationModel,
    TransformType,
)
from boomi_mule_converter.llm.model_router import LLMModelRouter, LLMTask
from boomi_mule_converter.template_engine.renderer import TemplateRenderer

from boomi_mule_converter.branding import LOG_ROOT

logger = logging.getLogger(f"{LOG_ROOT}.gen")

TRANSFORM_SYSTEM = """
You are a senior integration developer. Convert the source transformation logic to the target format.
Source type: {source_type}. Target type: {target_type}.
Return ONLY the target code — no explanation, no markdown fences.
"""

FLOW_SYSTEM = """
You are a senior MuleSoft developer. Generate a complete, production-ready Mule 4 XML flow from the IR process description.
Follow best practices: externalized configs, proper error handling, DataWeave transformations.
Return ONLY valid Mule 4 XML — no explanation, no markdown fences.
"""


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^```[\w]*\n?", "", t)
    t = re.sub(r"\n?```$", "", t)
    return t.strip()


class GeneratorAgent:
    """
    Single entry point for all Generator LLM tasks.

    Target plugins and Boomi generators delegate LLM calls through
    ``complete_generator_task`` (implements GeneratorLLMGateway).
    """

    def __init__(
        self,
        model_router: Optional[LLMModelRouter] = None,
        renderer: Optional[TemplateRenderer] = None,
    ):
        self.router = model_router
        self.renderer = renderer or TemplateRenderer()
        from boomi_mule_converter.targets.mulesoft.generators.dataweave_generator import (
            DataWeaveGenerator,
        )
        from boomi_mule_converter.targets.mulesoft.generators.flow_generator import (
            MuleFlowGenerator,
        )

        self._dw_gen = DataWeaveGenerator(llm_gateway=self)
        self._flow_gen = MuleFlowGenerator(llm_gateway=self)

    def complete_generator_task(
        self,
        task: LLMTask,
        prompt: str,
        system: str = "",
    ) -> Optional[str]:
        """Gateway method — only Generator tasks may use the router."""
        if not self.router:
            return None
        if task not in (
            LLMTask.DATAWEAVE_GENERATION,
            LLMTask.FLOW_XML_GENERATION,
            LLMTask.GROOVY_ANALYSIS,
        ):
            logger.warning("[GEN] Refusing non-generator task: %s", task.value)
            return None
        return self.router.call(task, prompt, system)

    def infer_field_mappings_from_groovy(
        self,
        proc_name: str,
        entity: str,
        operation_types: List[str],
        endpoint_keys: List[str],
        groovy_snippets: str,
    ) -> Optional[Dict[str, Any]]:
        """Pre-DW analysis — GROOVY_ANALYSIS task (Generator path)."""
        prompt = (
            f"Boomi integration process: '{proc_name}'\n"
            f"Entity type: '{entity}'\n"
            f"Operation types: {operation_types}\n"
            f"Endpoint keys: {endpoint_keys}\n\n"
            f"Groovy scripts from the process:\n{groovy_snippets or 'None'}\n\n"
            "Infer field mappings from source XML to target API. Return JSON only:\n"
            '{"mappings": [{"source": "SourceField", "target": "target_field", '
            '"transform": "description or null"}]}'
        )
        system = (
            "You are a senior integration developer analysing Boomi process XML."
        )
        raw = self.complete_generator_task(LLMTask.GROOVY_ANALYSIS, prompt, system)
        if not raw:
            return None
        clean = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
        try:
            return json.loads(clean)
        except json.JSONDecodeError:
            logger.warning("[GEN] Groovy analysis returned non-JSON")
            return None

    def generate_boomi_dataweave(
        self,
        xf: TransformationModel,
        app_name: str,
    ) -> GeneratedArtifact:
        """Boomi map → DataWeave (deterministic + Generator LLM via gateway)."""
        import json as _json

        map_fields: List[Dict[str, Any]] = []
        if xf.raw_source:
            try:
                parsed = _json.loads(xf.raw_source)
                if isinstance(parsed, list):
                    map_fields = parsed
            except Exception:
                pass

        tt = (
            xf.transform_type.value
            if hasattr(xf.transform_type, "value")
            else str(xf.transform_type)
        )
        groovy = xf.raw_source if xf.transform_type == TransformType.JAVA else None
        raw = xf.raw_source if xf.transform_type == TransformType.XSLT else None

        result = self._dw_gen.generate(
            map_name=xf.name,
            map_fields=map_fields,
            groovy_code=groovy,
            raw_source=raw,
            transform_type=tt,
        )

        safe_name = xf.name.lower().replace(" ", "-").replace("_", "-")
        return GeneratedArtifact(
            artifact_id=f"dw_{xf.transform_id}",
            artifact_type="dataweave",
            file_path=f"src/main/resources/dwl/{safe_name}.dwl",
            content=result["dw_code"],
            ir_element_ids=[xf.transform_id],
            confidence=result.get("confidence", 0.5),
            ai_generated=result.get("method") == "llm",
            metadata={
                "generation_method": result.get("method"),
                "model_used": result.get("model_used"),
                "generator_agent": True,
            },
        )

    def generate_boomi_flow(
        self,
        process: ProcessModel,
        ir: IntermediateRepresentation,
        app_name: str,
    ) -> GeneratedArtifact:
        """Boomi process → Mule flow XML (graph deterministic + Generator LLM)."""
        art = self._flow_gen.generate(process, ir, app_name)
        art.metadata = {**art.metadata, "generator_agent": True}
        return art

    def generate_transformation(
        self,
        xf: TransformationModel,
        ir: IntermediateRepresentation,
        context: GenerationContext,
    ) -> GeneratedArtifact:
        result = self._deterministic_transform(xf, context)
        if result:
            logger.debug("[GEN] Deterministic transform: %s", xf.name)
            return GeneratedArtifact(
                artifact_id=f"art-{xf.transform_id}",
                artifact_type="dataweave",
                file_path=f"src/main/resources/dwl/{xf.name}.dwl",
                content=result,
                ir_element_ids=[xf.transform_id],
                confidence=0.95,
                ai_generated=False,
            )

        if self.router and xf.raw_source:
            logger.info("[GEN] LLM transform: %s (type=%s)", xf.name, xf.transform_type)
            content = self._llm_transform(xf)
            return GeneratedArtifact(
                artifact_id=f"art-{xf.transform_id}",
                artifact_type="dataweave",
                file_path=f"src/main/resources/dwl/{xf.name}.dwl",
                content=content,
                ir_element_ids=[xf.transform_id],
                confidence=0.72,
                ai_generated=True,
                metadata={"model_task": LLMTask.DATAWEAVE_GENERATION.value},
            )

        logger.warning("[GEN] Stub for transform: %s", xf.name)
        return GeneratedArtifact(
            artifact_id=f"art-{xf.transform_id}",
            artifact_type="dataweave",
            file_path=f"src/main/resources/dwl/{xf.name}.dwl",
            content=self._stub_transform(xf),
            ir_element_ids=[xf.transform_id],
            confidence=0.3,
            ai_generated=False,
            metadata={"requires_manual_completion": True},
        )

    def _deterministic_transform(
        self,
        xf: TransformationModel,
        ctx: GenerationContext,
    ) -> Optional[str]:
        if xf.transform_type.value == "mapping" and not xf.raw_source:
            return "%dw 2.0\noutput application/json\n---\npayload"

        if xf.raw_source and xf.transform_type.value == "xslt":
            if "<xsl:copy-of" in xf.raw_source and xf.raw_source.count("<xsl:") < 3:
                return "%dw 2.0\noutput application/xml\n---\npayload"

        return None

    def _llm_transform(self, xf: TransformationModel) -> str:
        system = TRANSFORM_SYSTEM.format(
            source_type=xf.transform_type.value,
            target_type="dataweave",
        )
        prompt = (
            f"Transform name: {xf.name}\n"
            f"Source format: {xf.source_format}\n"
            f"Target format: {xf.target_format}\n"
            f"Logic summary: {xf.logic_summary or 'N/A'}\n"
            f"Source code:\n{xf.raw_source or 'Not available'}\n\n"
            "Generate the DataWeave 2.0 transformation."
        )
        text = self.router.call(LLMTask.DATAWEAVE_GENERATION, prompt, system)
        return _strip_fences(text) if text else self._stub_transform(xf)

    def _stub_transform(self, xf: TransformationModel) -> str:
        return (
            f"// TODO: Implement transformation '{xf.name}'\n"
            f"// Source type: {xf.transform_type.value}\n"
            "%dw 2.0\noutput application/json\n---\n// MANUAL IMPLEMENTATION REQUIRED\npayload"
        )

    def generate_flow(
        self,
        process: ProcessModel,
        ir: IntermediateRepresentation,
        context: GenerationContext,
        template_content: Optional[str] = None,
    ) -> GeneratedArtifact:
        safe_name = process.name.lower().replace(" ", "-")
        file_path = f"src/main/mule/{safe_name}.xml"

        if template_content and not process.requires_ai:
            rendered = self.renderer.render_string(
                template_content,
                {
                    "process": process.model_dump(),
                    "ir": ir.to_dict(),
                    "context": context.__dict__,
                },
            )
            return GeneratedArtifact(
                artifact_id=f"art-flow-{process.process_id}",
                artifact_type="flow",
                file_path=file_path,
                content=rendered,
                ir_element_ids=[process.process_id],
                confidence=0.92,
                ai_generated=False,
            )

        use_llm = self.router and (
            process.requires_ai or process.complexity_score >= 7
        )
        if use_llm:
            content = self._llm_flow(process, ir, context)
            return GeneratedArtifact(
                artifact_id=f"art-flow-{process.process_id}",
                artifact_type="flow",
                file_path=file_path,
                content=content,
                ir_element_ids=[process.process_id],
                confidence=0.68,
                ai_generated=True,
                metadata={"model_task": LLMTask.FLOW_XML_GENERATION.value},
            )

        return GeneratedArtifact(
            artifact_id=f"art-flow-{process.process_id}",
            artifact_type="flow",
            file_path=file_path,
            content=self._stub_flow(process),
            ir_element_ids=[process.process_id],
            confidence=0.4,
            ai_generated=False,
            metadata={"requires_manual_completion": True},
        )

    def _llm_flow(
        self,
        process: ProcessModel,
        ir: IntermediateRepresentation,
        ctx: GenerationContext,
    ) -> str:
        proc_summary = {
            "name": process.name,
            "trigger_type": process.trigger_type.value,
            "trigger_config": process.trigger_config,
            "steps": [
                {"type": s.step_type, "description": s.description}
                for s in process.steps
            ],
            "error_handlers": [
                {"exception": eh.exception_type, "strategy": eh.strategy}
                for eh in process.error_handlers
            ],
        }
        prompt = (
            f"Generate a Mule 4 flow XML for the following integration process:\n"
            f"{json.dumps(proc_summary, indent=2)}\n\n"
            f"Target runtime: {ctx.target_runtime}\n"
            f"Architecture style: {ctx.architecture_style}\n"
        )
        text = self.router.call(LLMTask.FLOW_XML_GENERATION, prompt, FLOW_SYSTEM)
        return _strip_fences(text) if text else self._stub_flow(process)

    def _stub_flow(self, process: ProcessModel) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns="http://www.mulesoft.org/schema/mule/core"
      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
      xsi:schemaLocation="http://www.mulesoft.org/schema/mule/core
        http://www.mulesoft.org/schema/mule/core/current/mule.xsd">

    <flow name="{process.name}">
        <logger level="INFO" message="Flow {process.name} - stub (manual implementation)"/>
    </flow>

</mule>"""
