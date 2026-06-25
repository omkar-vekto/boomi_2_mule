"""Stage 2 — deterministic planner/risk, artifact validator, fixer wiring."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, ValidationError
from boomi_mule_converter.agents.fixer_agent import FixerAgent
from boomi_mule_converter.agents.planner_agent import PlannerAgent
from boomi_mule_converter.agents.risk_analyst_agent import RiskAnalystAgent
from boomi_mule_converter.llm.model_router import LLMModelRouter, LLMTask


class TestPlannerDeterministic(unittest.TestCase):

    def test_plan_has_no_llm_dependency(self):
        planner = PlannerAgent()
        self.assertFalse(hasattr(planner, "llm"))


class TestRiskDeterministic(unittest.TestCase):

    def test_analyse_has_no_llm(self):
        agent = RiskAnalystAgent()
        self.assertFalse(hasattr(agent, "llm"))


class TestArtifactValidator(unittest.TestCase):

    def setUp(self):
        self.validator = ArtifactValidator()

    def test_valid_mule_xml_passes(self):
        art = GeneratedArtifact(
            artifact_id="f1",
            artifact_type="flow",
            file_path="src/main/mule/a.xml",
            content='<?xml version="1.0"?><mule xmlns="http://www.mulesoft.org/schema/mule/core"></mule>',
        )
        r = self.validator.validate(art)
        self.assertTrue(r.passed)

    def test_invalid_xml_fails(self):
        art = GeneratedArtifact(
            artifact_id="f2",
            artifact_type="flow",
            file_path="src/main/mule/b.xml",
            content="<mule><unclosed>",
        )
        r = self.validator.validate(art)
        self.assertFalse(r.passed)
        self.assertTrue(any(e.rule_id == "mule.xml.well_formed" for e in r.errors))

    def test_dataweave_missing_header_fails(self):
        art = GeneratedArtifact(
            artifact_id="d1",
            artifact_type="dataweave",
            file_path="src/main/resources/dwl/x.dwl",
            content="output application/json\n---\npayload",
        )
        r = self.validator.validate(art)
        self.assertFalse(r.passed)


class TestFixerWithMockRouter(unittest.TestCase):

    def test_fixer_calls_validation_fix_task(self):
        router = MagicMock()
        router.call.return_value = (
            '<?xml version="1.0"?>'
            '<mule xmlns="http://www.mulesoft.org/schema/mule/core"></mule>'
        )
        fixer = FixerAgent(model_router=router, max_attempts=2)
        validator = ArtifactValidator()

        art = GeneratedArtifact(
            artifact_id="f1",
            artifact_type="flow",
            file_path="src/main/mule/a.xml",
            content="<mule><broken>",
        )
        errors = [
            ValidationError(
                artifact_id="f1",
                severity="error",
                message="XML parse error",
                rule_id="mule.xml.well_formed",
            )
        ]
        result = fixer.fix(art, errors, validator_fn=validator.validate)
        self.assertTrue(result.fixed)
        router.call.assert_called()
        call_args = router.call.call_args
        self.assertEqual(call_args[0][0], LLMTask.VALIDATION_FIX)


if __name__ == "__main__":
    unittest.main()
