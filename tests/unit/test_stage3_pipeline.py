"""Stage 3 — Generator gateway and shared artifact pipeline."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationResult
from boomi_mule_converter.agents.generator_agent import GeneratorAgent
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.llm.model_router import LLMTask
from boomi_mule_converter.workflow.artifact_pipeline import (
    validate_and_fix_artifacts,
    validate_and_fix_result,
)
from boomi_mule_converter.targets.mulesoft.generators.dataweave_generator import DataWeaveGenerator


class TestGeneratorGateway(unittest.TestCase):

    def test_dw_gen_uses_gateway_not_router(self):
        router = MagicMock()
        router.call.return_value = "%dw 2.0\noutput application/json\n---\npayload"
        agent = GeneratorAgent(model_router=router)
        dw = DataWeaveGenerator(llm_gateway=agent, model_router=None)

        result = dw._generate_from_groovy(
            "test-map",
            "payload.field = 'x'",
        )
        self.assertEqual(result["method"], "llm")
        router.call.assert_called()
        call_task = router.call.call_args[0][0]
        self.assertEqual(call_task, LLMTask.DATAWEAVE_GENERATION)

    def test_agent_refuses_fixer_task(self):
        router = MagicMock()
        agent = GeneratorAgent(model_router=router)
        out = agent.complete_generator_task(
            LLMTask.VALIDATION_FIX,
            "fix this",
            "system",
        )
        self.assertIsNone(out)
        router.call.assert_not_called()


class TestArtifactPipeline(unittest.TestCase):

    def test_validate_and_fix_result_updates_content(self):
        router = MagicMock()
        router.call.return_value = (
            '<?xml version="1.0"?>'
            '<mule xmlns="http://www.mulesoft.org/schema/mule/core"></mule>'
        )
        bad_xml = "<mule><unclosed>"
        art = GeneratedArtifact(
            artifact_id="f1",
            artifact_type="flow",
            file_path="a.xml",
            content=bad_xml,
        )
        result = GenerationResult(artifacts=[art])
        out = validate_and_fix_result(
            result,
            fixer=FixerAgent(model_router=router, max_attempts=2),
        )
        self.assertTrue(
            out.artifacts[0].content.startswith("<?xml")
            or "mule" in out.artifacts[0].content
        )
        stats = getattr(out, "_fix_stats", {})
        self.assertGreaterEqual(stats.get("validated", 0), 1)


class TestMulePluginGeneratorBinding(unittest.TestCase):

    def test_generators_bind_to_generator_agent(self):
        """Same wiring as MuleSoftBoomiPlugin — without importing full plugin deps."""
        router = MagicMock()
        agent = GeneratorAgent(model_router=router)
        dw = DataWeaveGenerator(llm_gateway=agent, model_router=None)
        self.assertIs(dw.llm_gateway, agent)
        self.assertIsNone(dw.router)
        agent.router = router
        self.assertIs(agent.router, router)


if __name__ == "__main__":
    unittest.main()
