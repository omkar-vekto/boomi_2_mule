"""Unit tests for env-driven Gemini-only LLM routing."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from boomi_mule_converter.llm.config import GEMINI_FALLBACK_MODEL
from boomi_mule_converter.llm.env_config import ENV_GEMINI_MODEL
from boomi_mule_converter.llm.model_router import (
    FIXER_TASKS,
    GENERATOR_TASKS,
    LLMModelRouter,
    LLMTask,
    _DEPRECATED_TASK_NAMES,
)


class TestLLMTaskPolicy(unittest.TestCase):

    def test_only_generator_and_fixer_tasks(self):
        self.assertEqual(len(LLMTask), 4)
        self.assertEqual(GENERATOR_TASKS | FIXER_TASKS, set(LLMTask))

    def test_deprecated_tasks_not_in_enum(self):
        for name in _DEPRECATED_TASK_NAMES:
            with self.assertRaises(ValueError):
                LLMTask(name)


class TestEnvDrivenModels(unittest.TestCase):

    def test_defaults_from_env(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_GEMINI_MODEL, None)
            router = LLMModelRouter()
        for task in LLMTask:
            cfg = router.routing[task]
            self.assertEqual(cfg["preferred"], "gemini-3.5-flash")
            self.assertEqual(cfg["fallback"], [GEMINI_FALLBACK_MODEL])

    def test_custom_env_models_all_tasks(self):
        with mock.patch.dict(
            os.environ, {ENV_GEMINI_MODEL: "gemini-3.5-flash"}, clear=False
        ):
            router = LLMModelRouter()
        for task in LLMTask:
            cfg = router.routing[task]
            self.assertEqual(cfg["preferred"], "gemini-3.5-flash")
            self.assertEqual(cfg["fallback"], [GEMINI_FALLBACK_MODEL])

    def test_from_config_is_alias_for_from_env(self):
        with mock.patch.dict(
            os.environ, {ENV_GEMINI_MODEL: "gemini-3.5-flash"}, clear=False
        ):
            router = LLMModelRouter.from_config("/nonexistent/llm_routing.yaml")
        self.assertTrue(router.global_config.enforce_gemini_only)
        self.assertEqual(router._model_chain[0], "gemini-3.5-flash")

    def test_all_tasks_same_model_chain(self):
        with mock.patch.dict(
            os.environ, {ENV_GEMINI_MODEL: "gemini-3.5-flash"}, clear=False
        ):
            router = LLMModelRouter()
        self.assertEqual(
            router._build_model_chain(router.routing[LLMTask.FLOW_XML_GENERATION], None),
            ["gemini-3.5-flash", GEMINI_FALLBACK_MODEL],
        )

    def test_env_fallback_is_ignored(self):
        with mock.patch.dict(
            os.environ,
            {
                ENV_GEMINI_MODEL: "gemini-3.5-flash",
                "BOOMI_MULE_GEMINI_FALLBACK_MODEL": "gemini-2.5-flash",
            },
            clear=False,
        ):
            router = LLMModelRouter()
        self.assertEqual(router._model_chain[1], GEMINI_FALLBACK_MODEL)

    def test_cache_key_deterministic(self):
        router = LLMModelRouter()
        k1 = router._cache_key("model-a", "system", "prompt text")
        k2 = router._cache_key("model-a", "system", "prompt text")
        self.assertEqual(k1, k2)

    def test_max_tokens_env_override(self):
        with mock.patch.dict(
            os.environ,
            {
                ENV_GEMINI_MODEL: "gemini-3.5-flash",
                "BOOMI_MULE_GEMINI_MAX_OUTPUT_TOKENS": "4096",
            },
            clear=False,
        ):
            router = LLMModelRouter()
        self.assertEqual(
            router.routing[LLMTask.FLOW_XML_GENERATION]["max_tokens"], 4096
        )


if __name__ == "__main__":
    unittest.main()
