"""
Dell Boomi → Mule 4 — IR Validator
Schema + semantic validation of the Intermediate Representation.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List
from .schema import IntermediateRepresentation


@dataclass
class IRValidationResult:
    valid: bool = True
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def add_error(self, msg: str):
        self.errors.append(msg)
        self.valid = False

    def add_warning(self, msg: str):
        self.warnings.append(msg)


class IRValidator:
    """Validates an IR document for schema completeness and semantic consistency."""

    def validate(self, ir: IntermediateRepresentation) -> IRValidationResult:
        result = IRValidationResult()
        self._check_solution(ir, result)
        self._check_processes(ir, result)
        self._check_endpoints(ir, result)
        self._check_transformations(ir, result)
        self._check_cross_references(ir, result)
        self._check_confidence(ir, result)
        return result

    def _check_solution(self, ir, r):
        if not ir.solution.name:
            r.add_error("solution.name is required")
        if not ir.solution.target_runtime:
            r.add_error("solution.target_runtime is required")

    def _check_processes(self, ir, r):
        ids = set()
        for p in ir.processes:
            if p.process_id in ids:
                r.add_error(f"Duplicate process_id: {p.process_id}")
            ids.add(p.process_id)
            if not p.name:
                r.add_error(f"process {p.process_id}: name is required")
            if p.complexity_score > 7 and not p.requires_ai:
                r.add_warning(f"process {p.name}: complexity={p.complexity_score} but requires_ai=False")
            if p.confidence < 0.5:
                r.add_warning(f"process {p.name}: very low confidence ({p.confidence})")

    def _check_endpoints(self, ir, r):
        for ep in ir.endpoints:
            if ep.host_property and ep.host_property.startswith("http"):
                r.add_error(f"endpoint {ep.name}: host_property must be a property key, not a literal URL")

    def _check_transformations(self, ir, r):
        process_ids = {p.process_id for p in ir.processes}
        for xf in ir.transformations:
            if xf.process_id and xf.process_id not in process_ids:
                r.add_warning(f"transformation {xf.name}: references unknown process_id {xf.process_id}")

    def _check_cross_references(self, ir, r):
        endpoint_ids  = {ep.endpoint_id for ep in ir.endpoints}
        transform_ids = {xf.transform_id for xf in ir.transformations}
        for p in ir.processes:
            for step in p.steps:
                if step.endpoint_id and step.endpoint_id not in endpoint_ids:
                    r.add_warning(f"process {p.name} step {step.step_id}: unknown endpoint_id {step.endpoint_id}")
                if step.transform_id and step.transform_id not in transform_ids:
                    r.add_warning(f"process {p.name} step {step.step_id}: unknown transform_id {step.transform_id}")

    def _check_confidence(self, ir, r):
        overall = ir.compute_overall_confidence()
        if overall < 0.6:
            r.add_warning(f"Overall IR confidence is low ({overall:.2f}). Many items may require manual review.")
