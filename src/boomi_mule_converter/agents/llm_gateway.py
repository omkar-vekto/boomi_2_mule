"""
Protocol for Generator-scoped LLM access.

Only GeneratorAgent implements this; low-level generators call it
instead of holding an LLMModelRouter directly.
"""
from __future__ import annotations

from typing import Optional, Protocol

from boomi_mule_converter.llm.model_router import LLMTask


class GeneratorLLMGateway(Protocol):
    """LLM calls for Generator tasks only."""

    def complete_generator_task(
        self,
        task: LLMTask,
        prompt: str,
        system: str = "",
    ) -> Optional[str]:
        """Return response text or None if unavailable."""
