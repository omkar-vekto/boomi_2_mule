"""
Dell Boomi → Mule 4 — Plugin Base Contracts
All plugin types implement these abstract base classes.
The core platform ONLY depends on these contracts, never on plugin internals.
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from boomi_mule_converter.ir.schema import IntermediateRepresentation


# ── Shared result types ────────────────────────────────────────────────────────

@dataclass
class UnpackResult:
    workspace:      Path
    file_inventory: List[str] = field(default_factory=list)
    source_type:    str = "unknown"
    metadata:       Dict[str, Any] = field(default_factory=dict)


@dataclass
class GeneratedArtifact:
    artifact_id:   str
    artifact_type: str          # flow | config | transform | api_spec | test | pom | etc.
    file_path:     str          # relative path in output project
    content:       str
    ir_element_ids: List[str] = field(default_factory=list)   # traceability
    confidence:    float = 1.0
    ai_generated:  bool = False
    metadata:      Dict[str, Any] = field(default_factory=dict)


@dataclass
class GenerationResult:
    artifacts:      List[GeneratedArtifact] = field(default_factory=list)
    errors:         List[str] = field(default_factory=list)
    warnings:       List[str] = field(default_factory=list)
    overall_confidence: float = 1.0


@dataclass
class ValidationError:
    artifact_id: str
    severity:    str    # error | warning
    message:     str
    line:        Optional[int] = None
    rule_id:     Optional[str] = None


@dataclass
class ValidationResult:
    artifact_id: str
    passed:      bool = True
    errors:      List[ValidationError] = field(default_factory=list)
    warnings:    List[ValidationError] = field(default_factory=list)


@dataclass
class FixResult:
    artifact_id:     str
    fixed:           bool = False
    fixed_content:   Optional[str] = None
    attempts:        int = 0
    fix_description: Optional[str] = None


@dataclass
class GenerationContext:
    target_runtime:     str
    template_pack_id:   str
    framework_pack_ids: List[str] = field(default_factory=list)
    architecture_style: str = "lift_shift"
    options:            Dict[str, Any] = field(default_factory=dict)


# ── Source Adapter Plugin ──────────────────────────────────────────────────────

class SourceAdapterPlugin(ABC):
    """
    Contract for all source technology parsers.
    Implement one class per source technology (BW5, BW6, IIB, Boomi, etc.)
    """

    @property
    @abstractmethod
    def plugin_id(self) -> str:
        """Unique identifier, e.g. 'tibco_bw5', 'ibm_iib_ace'"""

    @property
    @abstractmethod
    def plugin_name(self) -> str:
        """Human-readable name"""

    @property
    @abstractmethod
    def supported_source_types(self) -> List[str]:
        """File extensions or type strings this plugin handles"""

    @abstractmethod
    def detect(self, package_path: Path) -> bool:
        """Return True if this plugin can handle the given package."""

    @abstractmethod
    def unpack(self, package_path: Path, workspace: Path) -> UnpackResult:
        """Extract and inventory the source package."""

    @abstractmethod
    def parse(self, unpacked: UnpackResult) -> Dict[str, Any]:
        """Parse all source artifacts into a raw project model (plugin-internal)."""

    @abstractmethod
    def emit_ir(self, raw_project: Dict[str, Any], solution_name: str) -> IntermediateRepresentation:
        """
        Convert the raw project model into canonical IR.
        This is the ONLY place where source-specific knowledge touches the IR.
        """

    def plugin_version(self) -> str:
        return "1.0.0"


# ── Target Generator Plugin ────────────────────────────────────────────────────

class TargetGeneratorPlugin(ABC):
    """
    Contract for all target runtime generators.
    Implement one class per target technology (MuleSoft, Spring Boot, Camel, etc.)
    """

    @property
    @abstractmethod
    def plugin_id(self) -> str:
        """e.g. 'mulesoft', 'spring_boot', 'camel'"""

    @property
    @abstractmethod
    def supported_targets(self) -> List[str]:
        """Target runtime strings this plugin handles"""

    @abstractmethod
    def generate(
        self,
        ir: IntermediateRepresentation,
        context: GenerationContext,
    ) -> GenerationResult:
        """Generate all target artifacts from the IR."""

    @abstractmethod
    def get_artifact_manifest(self, ir: IntermediateRepresentation) -> List[Dict[str, str]]:
        """Return the expected list of artifacts before generation (for planning)."""

    def get_required_framework_packs(self) -> List[str]:
        return []

    def plugin_version(self) -> str:
        return "1.0.0"


# ── Validator Plugin ───────────────────────────────────────────────────────────

class ValidatorPlugin(ABC):
    """Contract for artifact validators."""

    @property
    @abstractmethod
    def validator_id(self) -> str: ...

    @property
    @abstractmethod
    def artifact_types(self) -> List[str]:
        """Which artifact types this validator handles."""

    @abstractmethod
    def validate(self, artifact: GeneratedArtifact, context: Dict[str, Any]) -> ValidationResult: ...

    @abstractmethod
    def fix(self, artifact: GeneratedArtifact, errors: List[ValidationError], llm_client: Any) -> FixResult: ...


# ── Template Pack Plugin ───────────────────────────────────────────────────────

class TemplatePackPlugin(ABC):
    """Provides Jinja2/Mustache templates for a target runtime."""

    @property
    @abstractmethod
    def pack_id(self) -> str: ...

    @property
    @abstractmethod
    def target_runtime(self) -> str: ...

    @abstractmethod
    def get_template(self, name: str) -> Optional[str]:
        """Return template content by name, or None if not found."""

    @abstractmethod
    def list_templates(self) -> List[str]: ...


# ── Architecture Style Pack Plugin ─────────────────────────────────────────────

class ArchitectureStylePackPlugin(ABC):
    """Applies an architecture style (API-led, event-driven, etc.) to the IR."""

    @property
    @abstractmethod
    def style_id(self) -> str: ...

    @abstractmethod
    def apply_style(self, ir: IntermediateRepresentation) -> IntermediateRepresentation:
        """Enrich/reshape the IR according to this architecture style."""

    @abstractmethod
    def get_decomposition_rules(self) -> List[Dict[str, Any]]: ...


# ── Framework Pack Plugin ──────────────────────────────────────────────────────

class FrameworkPackPlugin(ABC):
    """Cross-cutting framework: logging, error handling, observability, security."""

    @property
    @abstractmethod
    def pack_id(self) -> str: ...

    @property
    @abstractmethod
    def pack_type(self) -> str:
        """logging | error_handling | observability | security | cicd"""

    @abstractmethod
    def get_templates(self) -> Dict[str, str]:
        """Return dict of template_name -> template_content"""

    @abstractmethod
    def apply_to_ir(self, ir: IntermediateRepresentation) -> IntermediateRepresentation:
        """Inject framework configuration into the IR generation hints."""
