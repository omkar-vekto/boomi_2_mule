"""
Shared validate → fix → re-validate pipeline (Stage 3).

Used by BoomiMuleCoordinator and BoomiMuleConverter so both entry paths
apply the same deterministic validation and Fixer LLM policy.
"""
from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional

from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
from boomi_mule_converter.agents.base_plugin import (
    GeneratedArtifact,
    GenerationResult,
    ValidationResult,
)
from boomi_mule_converter.agents.fixer_agent import FixerAgent

logger = logging.getLogger("boomi.mule.pipeline")

# Artifact types that go through validate/fix
VALIDATABLE_TYPES = frozenset({
    "flow",
    "global_config",
    "dataweave",
    "transform",
    "api_spec",
    "munit",
    "error_handler",
})


def validate_and_fix_artifacts(
    artifacts: List[GeneratedArtifact],
    validator: Optional[ArtifactValidator] = None,
    fixer: Optional[FixerAgent] = None,
    on_event: Optional[Callable[[str, GeneratedArtifact, Dict], None]] = None,
) -> tuple[List[GeneratedArtifact], Dict[str, int], List[str]]:
    """
    Run deterministic validation and optional Fixer loop on each artifact.

    Returns:
        (updated_artifacts, fix_stats, warnings)
    """
    validator = validator or ArtifactValidator()
    fix_stats = {
        "validated": 0,
        "passed": 0,
        "failed": 0,
        "fixed": 0,
        "skipped_manual": 0,
    }
    warnings: List[str] = []

    for art in artifacts:
        if art.artifact_type not in VALIDATABLE_TYPES:
            continue

        fix_stats["validated"] += 1
        val = validator.validate(art)

        if val.passed:
            fix_stats["passed"] += 1
            continue

        fix_stats["failed"] += 1
        if on_event:
            on_event(
                "validation_failed",
                art,
                {"errors": [e.message for e in val.errors]},
            )

        if not fixer or not fixer.router:
            art.metadata["validation_errors"] = [e.message for e in val.errors]
            art.metadata["requires_manual_completion"] = True
            art.confidence = max(0.0, art.confidence - 0.3)
            fix_stats["skipped_manual"] += 1
            warnings.append(
                f"{art.file_path}: validation failed (no fixer/router configured)"
            )
            continue

        fix_result = fixer.fix(
            art,
            val.errors,
            validator_fn=validator.validate,
        )

        if fix_result.fixed and fix_result.fixed_content:
            art.content = fix_result.fixed_content
            art.metadata["fixed_by_llm"] = True
            art.metadata["fix_attempts"] = fix_result.attempts
            fix_stats["fixed"] += 1
            if on_event:
                on_event("fixed", art, {"attempts": fix_result.attempts})
            logger.info("[PIPELINE] Fixed %s", art.file_path)
        else:
            art.metadata["validation_errors"] = [e.message for e in val.errors]
            art.metadata["requires_manual_completion"] = True
            art.confidence = max(0.0, art.confidence - 0.3)
            fix_stats["skipped_manual"] += 1
            msg = (
                f"{art.file_path}: validation failed after "
                f"{fix_result.attempts} fix attempt(s)"
            )
            warnings.append(msg)
            if on_event:
                on_event("fix_exhausted", art, {"message": msg})

    return artifacts, fix_stats, warnings


def validate_and_fix_one(
    artifact: GeneratedArtifact,
    validator: Optional[ArtifactValidator] = None,
    fixer: Optional[FixerAgent] = None,
    on_event: Optional[Callable[[str, GeneratedArtifact, Dict], None]] = None,
) -> tuple[GeneratedArtifact, Dict[str, int], List[str]]:
    """Validate and optionally fix a single artifact (Stage 4 per-task loop)."""
    artifacts, stats, warnings = validate_and_fix_artifacts(
        [artifact],
        validator=validator,
        fixer=fixer,
        on_event=on_event,
    )
    return artifacts[0], stats, warnings


def validate_and_fix_result(
    result: GenerationResult,
    validator: Optional[ArtifactValidator] = None,
    fixer: Optional[FixerAgent] = None,
    on_event: Optional[Callable[[str, GeneratedArtifact, Dict], None]] = None,
) -> GenerationResult:
    """Apply validate/fix to a GenerationResult in place."""
    artifacts, fix_stats, warnings = validate_and_fix_artifacts(
        result.artifacts,
        validator=validator,
        fixer=fixer,
        on_event=on_event,
    )
    result.artifacts = artifacts
    result.warnings = list(result.warnings) + warnings
    result._fix_stats = fix_stats  # type: ignore[attr-defined]
    return result
