"""
Dell Boomi → Mule 4 — Fixer Agent

Deterministic validate → LLM fix (VALIDATION_FIX) → re-validate loop.
Only agent besides Generator that may call the LLM router.
"""
from __future__ import annotations

import re
from typing import Any, Callable, List, Optional

import logging

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, FixResult, ValidationError, ValidationResult
from boomi_mule_converter.llm.model_router import LLMModelRouter, LLMTask

from boomi_mule_converter.branding import LOG_ROOT

logger = logging.getLogger(f"{LOG_ROOT}.fixer")

FIXER_SYSTEM = """
You are an expert integration developer and code reviewer.
A generated artifact has failed validation. Fix ONLY the errors listed.
Return ONLY the corrected code — no explanation, no markdown fences.
"""


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    t = re.sub(r"^```[\w]*\n?", "", t)
    t = re.sub(r"\n?```$", "", t)
    return t.strip()


class FixerAgent:
    """Repairs artifacts using Gemini via LLMTask.VALIDATION_FIX."""

    def __init__(
        self,
        model_router: Optional[LLMModelRouter] = None,
        max_attempts: int = 3,
    ):
        self.router = model_router
        self.max_attempts = max_attempts

    def fix(
        self,
        artifact: GeneratedArtifact,
        errors: List[ValidationError],
        validator_fn: Optional[Callable[[GeneratedArtifact], ValidationResult]] = None,
    ) -> FixResult:
        if not self.router:
            logger.warning("[FIXER] No router — cannot fix %s", artifact.artifact_id)
            return FixResult(artifact_id=artifact.artifact_id, fixed=False, attempts=0)

        if not errors:
            return FixResult(
                artifact_id=artifact.artifact_id,
                fixed=True,
                fixed_content=artifact.content,
                attempts=0,
                fix_description="No errors to fix",
            )

        current_content = artifact.content
        active_errors = list(errors)

        for attempt in range(1, self.max_attempts + 1):
            logger.info(
                "[FIXER] Attempt %s/%s for %s",
                attempt,
                self.max_attempts,
                artifact.artifact_id,
            )

            error_summary = "\n".join(
                f"- [{e.severity.upper()}] {e.message}"
                + (f" (line {e.line})" if e.line else "")
                for e in active_errors
            )
            prompt = (
                f"Artifact type: {artifact.artifact_type}\n"
                f"File: {artifact.file_path}\n\n"
                f"Validation errors to fix:\n{error_summary}\n\n"
                f"Current content:\n{current_content}\n\n"
                "Provide the corrected content."
            )

            try:
                fixed_content = self.router.call(
                    LLMTask.VALIDATION_FIX,
                    prompt,
                    FIXER_SYSTEM,
                )
                if not fixed_content:
                    logger.warning("[FIXER] Empty response on attempt %s", attempt)
                    continue

                fixed_content = _strip_fences(fixed_content)

                if validator_fn:
                    test_artifact = GeneratedArtifact(
                        artifact_id=artifact.artifact_id,
                        artifact_type=artifact.artifact_type,
                        file_path=artifact.file_path,
                        content=fixed_content,
                        ir_element_ids=artifact.ir_element_ids,
                    )
                    re_result = validator_fn(test_artifact)
                    if re_result.passed:
                        logger.info("[FIXER] Fixed %s on attempt %s", artifact.artifact_id, attempt)
                        return FixResult(
                            artifact_id=artifact.artifact_id,
                            fixed=True,
                            fixed_content=fixed_content,
                            attempts=attempt,
                            fix_description=f"Fixed via VALIDATION_FIX (attempt {attempt})",
                        )
                    active_errors = re_result.errors
                    current_content = fixed_content
                    logger.warning(
                        "[FIXER] Still failing after attempt %s (%s errors)",
                        attempt,
                        len(active_errors),
                    )
                else:
                    return FixResult(
                        artifact_id=artifact.artifact_id,
                        fixed=True,
                        fixed_content=fixed_content,
                        attempts=attempt,
                        fix_description="Fixed by LLM (no re-validation)",
                    )

            except Exception as e:
                logger.error("[FIXER] Error on attempt %s: %s", attempt, e)

        logger.warning(
            "[FIXER] Could not fix %s after %s attempts",
            artifact.artifact_id,
            self.max_attempts,
        )
        return FixResult(
            artifact_id=artifact.artifact_id,
            fixed=False,
            attempts=self.max_attempts,
            fix_description="Max fix attempts exceeded — manual intervention required",
        )
