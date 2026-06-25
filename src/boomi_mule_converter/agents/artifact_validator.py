"""
Dell Boomi → Mule 4 — Artifact Validator (deterministic, no LLM)

Validates generated artifacts after the Generator phase.
Used by the Fixer validate → fix → re-validate loop.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, Dict, Optional

import logging

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, ValidationError, ValidationResult

logger = logging.getLogger("boomi.mule.validator")


class ArtifactValidator:
    """Rule-based validation for Mule/DW/RAML artifacts — no LLM."""

    def validate(
        self,
        artifact: GeneratedArtifact,
        context: Optional[Dict[str, Any]] = None,
    ) -> ValidationResult:
        ctx = context or {}
        result = ValidationResult(artifact_id=artifact.artifact_id, passed=True)

        if not (artifact.content or "").strip():
            result.passed = False
            result.errors.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="error",
                    message="Artifact content is empty",
                    rule_id="content.non_empty",
                )
            )
            return result

        atype = (artifact.artifact_type or "").lower()
        if atype in ("flow", "global_config", "munit") or self._looks_like_mule_xml(artifact):
            self._validate_mule_xml(artifact, result)
        elif atype in ("dataweave", "transform") or artifact.file_path.endswith(".dwl"):
            self._validate_dataweave(artifact, result)
        elif atype in ("api_spec", "raml") or artifact.file_path.endswith(".raml"):
            self._validate_raml(artifact, result)

        result.passed = len(result.errors) == 0
        return result

    def _looks_like_mule_xml(self, artifact: GeneratedArtifact) -> bool:
        c = artifact.content[:500].lower()
        return "<mule" in c or 'xmlns="http://www.mulesoft.org/schema/mule' in c

    def _validate_mule_xml(
        self,
        artifact: GeneratedArtifact,
        result: ValidationResult,
    ) -> None:
        try:
            ET.fromstring(artifact.content)
        except ET.ParseError as e:
            result.errors.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="error",
                    message=f"XML parse error: {e}",
                    rule_id="mule.xml.well_formed",
                )
            )
            return

        if "<mule" not in artifact.content.lower():
            result.warnings.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="warning",
                    message="Missing root <mule> element",
                    rule_id="mule.xml.root_element",
                )
            )

    def _validate_dataweave(
        self,
        artifact: GeneratedArtifact,
        result: ValidationResult,
    ) -> None:
        content = artifact.content
        if "%dw" not in content:
            result.errors.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="error",
                    message="DataWeave must contain %dw header",
                    rule_id="dw.header",
                )
            )
        if "---" not in content:
            result.errors.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="error",
                    message="DataWeave must contain --- separator",
                    rule_id="dw.separator",
                )
            )
        open_b = content.count("{")
        close_b = content.count("}")
        if open_b != close_b:
            result.warnings.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="warning",
                    message=f"Unbalanced braces: {{={open_b} }}={close_b}",
                    rule_id="dw.braces",
                )
            )

    def _validate_raml(
        self,
        artifact: GeneratedArtifact,
        result: ValidationResult,
    ) -> None:
        if not artifact.content.strip().startswith("#%RAML"):
            result.warnings.append(
                ValidationError(
                    artifact_id=artifact.artifact_id,
                    severity="warning",
                    message="RAML should start with #%RAML directive",
                    rule_id="raml.header",
                )
            )
