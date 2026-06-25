"""
Environment-driven Gemini primary model + API key.

Fallback model: boomi_mule_converter.llm.config.GEMINI_FALLBACK_MODEL (not env).
Env vars: BOOMI_MULE_* (GEMINI_MODEL accepted as alias for primary model).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Tuple

from boomi_mule_converter.branding import ENV_PREFIX
from boomi_mule_converter.llm.config import DEFAULT_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL

ENV_API_KEY = "GOOGLE_API_KEY"
ENV_GEMINI_MODEL = f"{ENV_PREFIX}GEMINI_MODEL"
ENV_MAX_OUTPUT_TOKENS = f"{ENV_PREFIX}GEMINI_MAX_OUTPUT_TOKENS"
ENV_MAX_LLM_CALLS = f"{ENV_PREFIX}MAX_LLM_CALLS_PER_PROJECT"

_ENV_ALIASES: dict[str, Tuple[str, ...]] = {
    ENV_GEMINI_MODEL: ("GEMINI_MODEL", "GOOGLE_GEMINI_MODEL"),
    ENV_MAX_OUTPUT_TOKENS: (),
    ENV_MAX_LLM_CALLS: (),
}


@dataclass(frozen=True)
class GeminiEnvConfig:
    api_key_env: str
    primary_model: str
    fallback_model: str
    max_output_tokens: int
    max_llm_calls_per_project: int

    @property
    def model_chain(self) -> List[str]:
        chain: List[str] = []
        for m in (self.primary_model, self.fallback_model):
            if m and m not in chain:
                chain.append(m)
        return chain


def _env_int(names: Tuple[str, ...], default: int) -> int:
    for name in names:
        raw = os.getenv(name, "").strip()
        if raw:
            try:
                return int(raw)
            except ValueError:
                pass
    return default


def _first_env(canonical: str, default: str) -> str:
    names = (canonical,) + _ENV_ALIASES.get(canonical, ())
    for name in names:
        val = os.getenv(name, "").strip()
        if val:
            return val
    return default


def load_gemini_env_config() -> GeminiEnvConfig:
    return GeminiEnvConfig(
        api_key_env=ENV_API_KEY,
        primary_model=_first_env(ENV_GEMINI_MODEL, DEFAULT_PRIMARY_MODEL),
        fallback_model=GEMINI_FALLBACK_MODEL,
        max_output_tokens=_env_int(
            (ENV_MAX_OUTPUT_TOKENS,) + _ENV_ALIASES.get(ENV_MAX_OUTPUT_TOKENS, ()),
            8192,
        ),
        max_llm_calls_per_project=_env_int(
            (ENV_MAX_LLM_CALLS,) + _ENV_ALIASES.get(ENV_MAX_LLM_CALLS, ()),
            300,
        ),
    )
