"""
Dell Boomi → Mule 4 — LLM Model Router (Gemini-only, Generator + Fixer tasks)

Model selection is environment-only (not YAML):
  GOOGLE_API_KEY, BOOMI_MULE_GEMINI_MODEL (fallback: core.llm.config.GEMINI_FALLBACK_MODEL)

One primary model for all tasks; one optional fallback on failure.
Operational limits (cache, budget, max_tokens) from env vars with code defaults.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from boomi_mule_converter.branding import ENV_PREFIX, LOG_ROOT
from boomi_mule_converter.llm.config import DEFAULT_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL
from boomi_mule_converter.llm.env_config import (
    ENV_API_KEY,
    ENV_MAX_LLM_CALLS,
    ENV_MAX_OUTPUT_TOKENS,
    GeminiEnvConfig,
    load_gemini_env_config,
)

logger = logging.getLogger(f"{LOG_ROOT}.router")

# Operational defaults (override via BOOMI_MULE_* env — no YAML)
_LLM_OPERATIONAL_DEFAULTS: Dict[str, Any] = {
    "global": {
        "provider": "gemini",
        "enforce_gemini_only": True,
        "api_key_env": "GOOGLE_API_KEY",
        "max_llm_calls_per_project": 300,
        "cache_responses": True,
        "cache_ttl_hours": 24,
        "retry_attempts": 2,
        "retry_backoff_seconds": 2.0,
        "log_token_usage": True,
    },
}

# ── Task types (Generator + Fixer only) ───────────────────────────────────────

class LLMTask(str, Enum):
    """LLM-backed tasks. Do not add design/planner/validator tasks here."""

    DATAWEAVE_GENERATION = "dataweave_generation"
    FLOW_XML_GENERATION  = "flow_xml_generation"
    GROOVY_ANALYSIS      = "groovy_analysis"
    VALIDATION_FIX       = "validation_fix"


GENERATOR_TASKS: FrozenSet[LLMTask] = frozenset({
    LLMTask.DATAWEAVE_GENERATION,
    LLMTask.FLOW_XML_GENERATION,
    LLMTask.GROOVY_ANALYSIS,
})

FIXER_TASKS: FrozenSet[LLMTask] = frozenset({
    LLMTask.VALIDATION_FIX,
})

_DEPRECATED_TASK_NAMES: FrozenSet[str] = frozenset({
    "architecture_design",
    "risk_analysis",
    "gap_analysis",
    "test_strategy",
    "raml_generation",
    "documentation",
})

# Legacy allowlist — superseded by env model chain at runtime
DEFAULT_ALLOWED_GEMINI_MODELS: Tuple[str, ...] = (
    DEFAULT_PRIMARY_MODEL,
    GEMINI_FALLBACK_MODEL,
)

MODEL_PROVIDER_MAP: Dict[str, str] = {}

DEFAULT_ROUTING: Dict[LLMTask, Dict[str, Any]] = {
    LLMTask.DATAWEAVE_GENERATION: {
        "agent": "generator",
        "max_tokens": 8192,
        "temperature": 0.0,
    },
    LLMTask.FLOW_XML_GENERATION: {
        "agent": "generator",
        "max_tokens": 8192,
        "temperature": 0.1,
    },
    LLMTask.GROOVY_ANALYSIS: {
        "agent": "generator",
        "max_tokens": 4096,
        "temperature": 0.0,
    },
    LLMTask.VALIDATION_FIX: {
        "agent": "fixer",
        "max_tokens": 8192,
        "temperature": 0.0,
    },
}

@dataclass
class RouterGlobalConfig:
    provider: str = "gemini"
    enforce_gemini_only: bool = True
    api_key_env: str = "GOOGLE_API_KEY"
    max_llm_calls_per_project: int = 300
    cache_responses: bool = True
    cache_ttl_hours: int = 24
    retry_attempts: int = 3
    retry_backoff_seconds: float = 2.0
    log_token_usage: bool = True
    allowed_models: Tuple[str, ...] = field(
        default_factory=lambda: DEFAULT_ALLOWED_GEMINI_MODELS
    )


@dataclass
class RouterResponse:
    content: str
    model_id: str
    provider: str
    task: LLMTask
    prompt_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    cached: bool = False
    cost_tier: str = "unknown"


@dataclass
class RouterAnalytics:
    calls_by_task: Dict[str, int] = field(default_factory=dict)
    tokens_by_model: Dict[str, int] = field(default_factory=dict)
    cached_calls: int = 0
    total_calls: int = 0
    failed_calls: int = 0
    cost_tier_counts: Dict[str, int] = field(default_factory=dict)

    def record(self, resp: RouterResponse) -> None:
        self.total_calls += 1
        task_k = resp.task.value
        self.calls_by_task[task_k] = self.calls_by_task.get(task_k, 0) + 1
        tok = resp.prompt_tokens + resp.output_tokens
        self.tokens_by_model[resp.model_id] = (
            self.tokens_by_model.get(resp.model_id, 0) + tok
        )
        self.cost_tier_counts[resp.cost_tier] = (
            self.cost_tier_counts.get(resp.cost_tier, 0) + 1
        )
        if resp.cached:
            self.cached_calls += 1

    def summary(self) -> Dict[str, Any]:
        return {
            "total_calls": self.total_calls,
            "total_tokens": sum(self.tokens_by_model.values()),
            "cache_hits": self.cached_calls,
            "cache_rate": (
                f"{self.cached_calls / max(self.total_calls, 1) * 100:.1f}%"
            ),
            "calls_by_task": self.calls_by_task,
            "tokens_by_model": self.tokens_by_model,
            "cost_tier_counts": self.cost_tier_counts,
        }


class LLMModelRouter:
    """
    Routes Generator/Fixer LLM tasks to Gemini models.

    Usage:
        router = LLMModelRouter.from_config()
        resp = router.complete(LLMTask.DATAWEAVE_GENERATION, prompt, system)
    """

    def __init__(
        self,
        routing: Optional[Dict[LLMTask, Dict[str, Any]]] = None,
        global_config: Optional[RouterGlobalConfig] = None,
    ):
        self.routing = dict(routing or DEFAULT_ROUTING)
        self.global_config = global_config or RouterGlobalConfig()
        self._analytics_store = RouterAnalytics()
        self._cache: Dict[str, RouterResponse] = {}
        self._load_operational_from_env()
        self._apply_env_config()
        self._normalize_routing()

    @classmethod
    def from_env(cls) -> "LLMModelRouter":
        """Canonical factory — models and API key from environment only."""
        return cls()

    @classmethod
    def from_config(cls, config_path: Optional[str] = None) -> "LLMModelRouter":
        """Backward-compatible alias; config_path is ignored (no YAML)."""
        if config_path:
            logger.debug("[ROUTER] config_path ignored — using env + defaults")
        return cls.from_env()

    def _load_operational_from_env(self) -> None:
        """Apply code defaults + BOOMI_MULE_* env overrides."""
        section = dict(_LLM_OPERATIONAL_DEFAULTS.get("global") or {})
        max_calls = os.getenv(ENV_MAX_LLM_CALLS, "")
        if max_calls:
            try:
                section["max_llm_calls_per_project"] = int(max_calls)
            except ValueError:
                pass
        for key, env_name in (
            ("cache_responses", f"{ENV_PREFIX}LLM_CACHE"),
            ("log_token_usage", f"{ENV_PREFIX}LLM_LOG_TOKENS"),
        ):
            raw = os.getenv(env_name, "").strip().lower()
            if raw in ("0", "false", "no"):
                section[key] = False
            elif raw in ("1", "true", "yes"):
                section[key] = True
        self._load_global_section(section)
        max_out = os.getenv(ENV_MAX_OUTPUT_TOKENS, "").strip()
        if max_out:
            try:
                mt = int(max_out)
                for task in LLMTask:
                    self.routing.setdefault(task, dict(DEFAULT_ROUTING[task]))
                    self.routing[task]["max_tokens"] = mt
            except ValueError:
                pass

    def _load_global_section(self, section: Dict[str, Any]) -> None:
        if not section:
            return
        g = self.global_config
        if "provider" in section:
            g.provider = str(section["provider"])
        if "enforce_gemini_only" in section:
            g.enforce_gemini_only = bool(section["enforce_gemini_only"])
        if "api_key_env" in section:
            g.api_key_env = str(section["api_key_env"])
        if "max_llm_calls_per_project" in section:
            g.max_llm_calls_per_project = int(section["max_llm_calls_per_project"])
        if "cache_responses" in section:
            g.cache_responses = bool(section["cache_responses"])
        if "cache_ttl_hours" in section:
            g.cache_ttl_hours = int(section["cache_ttl_hours"])
        if "retry_attempts" in section:
            g.retry_attempts = int(section["retry_attempts"])
        if "retry_backoff_seconds" in section:
            g.retry_backoff_seconds = float(section["retry_backoff_seconds"])
        if "log_token_usage" in section:
            g.log_token_usage = bool(section["log_token_usage"])

    def _apply_env_config(self) -> None:
        """Single model chain from environment — applied to every LLM task."""
        self.gemini_env = load_gemini_env_config()
        self._model_chain = list(self.gemini_env.model_chain)
        if not self._model_chain:
            self._model_chain = [DEFAULT_PRIMARY_MODEL]
        self._allowed_models = set(self._model_chain)
        for model_id in self._model_chain:
            MODEL_PROVIDER_MAP[model_id] = "gemini"

        self.global_config.api_key_env = self.gemini_env.api_key_env
        self.global_config.allowed_models = tuple(self._model_chain)
        self.global_config.max_llm_calls_per_project = (
            self.gemini_env.max_llm_calls_per_project
        )
        # Align retry attempts with primary + fallback only
        self.global_config.retry_attempts = min(
            self.global_config.retry_attempts,
            len(self._model_chain),
        ) or 1

        env_max_tokens = self.gemini_env.max_output_tokens
        for task in LLMTask:
            cfg = self.routing.setdefault(task, dict(DEFAULT_ROUTING[task]))
            cfg["preferred"] = self._model_chain[0]
            cfg["fallback"] = self._model_chain[1:]
            if not cfg.get("max_tokens"):
                cfg["max_tokens"] = env_max_tokens

        logger.info(
            "[ROUTER] Env models: primary=%s fallback=%s (all tasks)",
            self._model_chain[0],
            self._model_chain[1] if len(self._model_chain) > 1 else "none",
        )

    def _normalize_routing(self) -> None:
        """Ensure every LLMTask has routing metadata."""
        for task in LLMTask:
            if task not in self.routing:
                self.routing[task] = dict(DEFAULT_ROUTING[task])
            cfg = self.routing[task]
            cfg["preferred"] = self._model_chain[0]
            cfg["fallback"] = self._model_chain[1:]

    def _build_model_chain(
        self,
        cfg: Dict[str, Any],
        override_model: Optional[str],
    ) -> List[str]:
        if override_model:
            if override_model in self._allowed_models:
                return [override_model]
            logger.warning(
                "[ROUTER] override_model '%s' not in env chain — using env chain",
                override_model,
            )
        return list(self._model_chain)

    def _check_budget(self) -> None:
        max_calls = self.global_config.max_llm_calls_per_project
        if self._analytics_store.total_calls >= max_calls:
            raise RuntimeError(
                f"LLM budget exceeded: {self._analytics_store.total_calls} "
                f">= max_llm_calls_per_project ({max_calls})"
            )

    def complete(
        self,
        task: LLMTask,
        prompt: str,
        system: str = "",
        override_model: Optional[str] = None,
    ) -> RouterResponse:
        """Route the prompt to the best Gemini model for this task."""
        if task not in GENERATOR_TASKS and task not in FIXER_TASKS:
            raise ValueError(f"Unsupported LLM task: {task}")

        self._check_budget()

        cfg = self.routing.get(task, DEFAULT_ROUTING[task])
        model_chain = self._build_model_chain(cfg, override_model)
        models_to_try = list(model_chain)

        if self.global_config.cache_responses:
            cache_key = self._cache_key(models_to_try[0], system, prompt)
            if cache_key in self._cache:
                resp = self._cache[cache_key]
                resp.cached = True
                self._analytics_store.record(resp)
                logger.debug("[ROUTER] Cache hit: %s → %s", task.value, models_to_try[0])
                return resp

        last_error: Optional[Exception] = None
        for model_id in models_to_try:
            try:
                start = time.time()
                content, usage = self._call_gemini(
                    model_id=model_id,
                    prompt=prompt,
                    system=system,
                    max_tokens=int(cfg.get("max_tokens", 2048)),
                    temperature=float(cfg.get("temperature", 0.0)),
                )
                latency = int((time.time() - start) * 1000)
                resp = RouterResponse(
                    content=content,
                    model_id=model_id,
                    provider="gemini",
                    task=task,
                    prompt_tokens=usage.get("prompt", 0),
                    output_tokens=usage.get("completion", 0),
                    latency_ms=latency,
                    cached=False,
                    cost_tier="env",
                )
                if self.global_config.cache_responses:
                    self._cache[self._cache_key(model_id, system, prompt)] = resp
                self._analytics_store.record(resp)
                if self.global_config.log_token_usage:
                    logger.info(
                        "[ROUTER] %s (%s) → %s | %s tokens | %dms",
                        task.value,
                        cfg.get("agent", "?"),
                        model_id,
                        usage.get("total", 0),
                        latency,
                    )
                return resp

            except Exception as e:
                logger.warning(
                    "[ROUTER] %s failed for %s: %s",
                    model_id,
                    task.value,
                    e,
                )
                last_error = e
                backoff = self.global_config.retry_backoff_seconds
                if backoff > 0 and model_id != models_to_try[-1]:
                    time.sleep(backoff)

        self._analytics_store.failed_calls += 1
        raise RuntimeError(
            f"All Gemini models failed for task {task.value}. Last error: {last_error}"
        )

    def _cache_key(self, model: str, system: str, prompt: str) -> str:
        return hashlib.sha256(f"{model}|{system}|{prompt}".encode()).hexdigest()

    def _call_gemini(
        self,
        model_id: str,
        prompt: str,
        system: str,
        max_tokens: int,
        temperature: float,
    ) -> Tuple[str, Dict[str, int]]:
        from google import genai as google_genai
        from google.genai import types as google_genai_types

        env_name = self.global_config.api_key_env
        api_key = os.getenv(env_name, "")
        if not api_key:
            raise RuntimeError(f"{env_name} is not set")

        client = google_genai.Client(api_key=api_key)
        full_prompt = f"{system}\n\n{prompt}" if system else prompt
        resp = client.models.generate_content(
            model=model_id,
            contents=full_prompt,
            config=google_genai_types.GenerateContentConfig(
                max_output_tokens=max_tokens,
                temperature=temperature,
            ),
        )
        usage = {"prompt": 0, "completion": 0, "total": 0}
        if getattr(resp, "usage_metadata", None):
            u = resp.usage_metadata
            usage = {
                "prompt": u.prompt_token_count or 0,
                "completion": u.candidates_token_count or 0,
                "total": u.total_token_count or 0,
            }
        text = resp.text or ""
        return text, usage

    def is_generator_task(self, task: LLMTask) -> bool:
        return task in GENERATOR_TASKS

    def is_fixer_task(self, task: LLMTask) -> bool:
        return task in FIXER_TASKS

    def get_task_agent(self, task: LLMTask) -> str:
        return str(self.routing.get(task, {}).get("agent", "unknown"))

    def get_analytics_summary(self) -> Dict[str, Any]:
        return self._analytics_store.summary()

    def call(
        self,
        task: LLMTask,
        prompt: str,
        system: str = "",
    ) -> Optional[str]:
        """Return content or None on failure (for graceful deterministic fallback)."""
        try:
            return self.complete(task, prompt, system).content
        except Exception as e:
            logger.warning("[ROUTER] call() failed for %s: %s", task.value, e)
            return None

    @property
    def analytics(self) -> RouterAnalytics:
        return self._analytics_store

    @analytics.setter
    def analytics(self, value: RouterAnalytics) -> None:
        self._analytics_store = value
