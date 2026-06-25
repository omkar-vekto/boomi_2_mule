"""
Dell Boomi → Mule 4 — Phase Governance Manager
Produces JSON + HTML review artifacts for every migration phase.
Directly from IIB/ACE governance model — JSON+HTML pairing, traceability, scorecards.
"""
from __future__ import annotations
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging; logger = logging.getLogger("boomi.mule.governance")
# IR imported lazily in methods that need it


@dataclass
class PhaseArtifact:
    phase:       str
    artifact_id: str
    name:        str
    json_path:   str
    html_path:   str
    data:        Dict[str, Any] = field(default_factory=dict)


class PhaseManager:
    """
    Produces structured governance artifacts at each phase.
    Every artifact is written as a JSON file + paired HTML file.
    """

    PHASES = ["analysis", "design", "mapping", "contract", "develop", "test", "deploy"]

    def __init__(self, output_root: Path):
        self.output_root = Path(output_root)

    def emit(self, phase: str, artifact_name: str, data: Dict[str, Any], migration_id: str) -> PhaseArtifact:
        """Write a JSON + HTML artifact pair for a phase."""
        phase_dir = self.output_root / "governance" / migration_id / phase
        phase_dir.mkdir(parents=True, exist_ok=True)

        json_path = phase_dir / f"{artifact_name}.json"
        html_path = phase_dir / f"{artifact_name}.html"

        # Write JSON
        json_path.write_text(json.dumps(data, indent=2))

        # Write HTML
        html_content = self._render_html(phase, artifact_name, data)
        html_path.write_text(html_content)

        logger.info(f"[GOVERNANCE] {phase}/{artifact_name} → {json_path}")
        return PhaseArtifact(
            phase=phase,
            artifact_id=f"{phase}-{artifact_name}",
            name=artifact_name,
            json_path=str(json_path),
            html_path=str(html_path),
            data=data,
        )

    def emit_scorecard(self, ir: Any, generation_result: Any, migration_id: str) -> PhaseArtifact:
        """Produce the migration scorecard — the key governance deliverable."""
        from boomi_mule_converter.agents.base_plugin import GenerationResult
        result: GenerationResult = generation_result

        total      = len(result.artifacts)
        ai_gen     = sum(1 for a in result.artifacts if a.ai_generated)
        det_gen    = total - ai_gen
        low_conf   = sum(1 for a in result.artifacts if a.confidence < 0.7)
        manual     = sum(1 for a in result.artifacts if a.metadata.get("requires_manual_completion"))

        scorecard = {
            "migration_id":        migration_id,
            "solution_name":       ir.solution.name,
            "generated_at":        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "totals": {
                "total_artifacts":         total,
                "deterministic_artifacts": det_gen,
                "ai_assisted_artifacts":   ai_gen,
                "low_confidence_artifacts": low_conf,
                "manual_intervention_required": manual,
            },
            "rates": {
                "automation_rate":         f"{(total - manual) / max(total, 1) * 100:.1f}%",
                "deterministic_rate":      f"{det_gen / max(total, 1) * 100:.1f}%",
                "ai_rate":                 f"{ai_gen / max(total, 1) * 100:.1f}%",
                "avg_confidence":          f"{sum(a.confidence for a in result.artifacts) / max(total, 1):.2f}",
            },
            "ir_summary": {
                "processes":       len(ir.processes),
                "transformations": len(ir.transformations),
                "endpoints":       len(ir.endpoints),
                "services":        len(ir.services),
                "overall_ir_confidence": ir.compute_overall_confidence(),
            },
            "manual_intervention_items": ir.governance.manual_intervention_items,
            "traceability_sample": ir.governance.traceability_matrix[:10],
        }

        return self.emit("deploy", "migration-scorecard", scorecard, migration_id)

    def emit_traceability_matrix(self, ir: Any, artifacts: List[Any], migration_id: str) -> PhaseArtifact:
        """Build full source → IR → artifact traceability matrix."""
        matrix = []
        for artifact in artifacts:
            for ir_id in artifact.ir_element_ids:
                # Find source file for this IR element
                proc = ir.get_process(ir_id)
                source_file = proc.source_file if proc else "N/A"
                matrix.append({
                    "source_element":    source_file or "N/A",
                    "ir_element_id":     ir_id,
                    "artifact_id":       artifact.artifact_id,
                    "artifact_file":     artifact.file_path,
                    "artifact_type":     artifact.artifact_type,
                    "confidence":        artifact.confidence,
                    "ai_generated":      artifact.ai_generated,
                })

        data = {
            "migration_id":   migration_id,
            "total_mappings": len(matrix),
            "matrix":         matrix,
        }
        return self.emit("develop", "traceability-matrix", data, migration_id)

    def emit_manual_intervention_report(self, ir: Any, migration_id: str) -> PhaseArtifact:
        """Produce the manual intervention report."""
        items = []
        for p in ir.processes:
            if p.confidence < 0.5 or (p.requires_ai and not p.steps):
                items.append({
                    "item_id":    p.process_id,
                    "item_type":  "process",
                    "name":       p.name,
                    "reason":     f"Confidence {p.confidence:.2f}, requires_ai={p.requires_ai}",
                    "effort":     "medium",
                    "risk":       "high" if p.confidence < 0.3 else "medium",
                })
        for xf in ir.transformations:
            if xf.confidence < 0.5:
                items.append({
                    "item_id":   xf.transform_id,
                    "item_type": "transformation",
                    "name":      xf.name,
                    "reason":    f"Confidence {xf.confidence:.2f}",
                    "effort":    "high" if xf.transform_type.value in ("java", "xslt") else "medium",
                    "risk":      "high",
                })

        data = {
            "migration_id": migration_id,
            "total_items":  len(items),
            "items":        items,
            "summary":      f"{len(items)} items require manual review or implementation.",
        }
        return self.emit("develop", "manual-intervention-report", data, migration_id)

    def _render_html(self, phase: str, artifact_name: str, data: Dict[str, Any]) -> str:
        """Render a clean HTML review artifact from the JSON data."""
        title   = f"{phase.upper()} — {artifact_name.replace('-', ' ').title()}"
        json_str = json.dumps(data, indent=2)
        rows = ""
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, (dict, list)):
                    val = f"<pre>{json.dumps(v, indent=2)}</pre>"
                else:
                    val = str(v)
                rows += f"<tr><td class='key'>{k}</td><td>{val}</td></tr>"

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>{title}</title>
  <style>
    body {{ font-family: 'Segoe UI', sans-serif; background:#0f172a; color:#e2e8f0; margin:0; }}
    .header {{ background:linear-gradient(135deg,#1e3a5f,#2563eb); padding:32px 40px; }}
    .header h1 {{ margin:0; font-size:1.8em; }} .header p {{ margin:4px 0; opacity:.8; }}
    .content {{ max-width:1100px; margin:32px auto; padding:0 20px; }}
    .section {{ background:#1e293b; border:1px solid #334155; border-radius:8px; margin-bottom:24px; overflow:hidden; }}
    .section-head {{ background:#0f172a; padding:14px 20px; border-bottom:2px solid #2563eb; }}
    .section-head h2 {{ margin:0; font-size:1.1em; color:#93c5fd; }}
    table {{ width:100%; border-collapse:collapse; }}
    td {{ padding:10px 16px; border-bottom:1px solid #1e293b; vertical-align:top; font-size:.9em; }}
    td.key {{ width:240px; font-weight:600; color:#7dd3fc; background:#0f172a; }}
    pre {{ background:#0a0f1e; padding:12px; border-radius:4px; overflow:auto; font-size:.8em; color:#a5f3fc; }}
    .badge {{ display:inline-block; padding:3px 10px; border-radius:12px; font-size:.8em; font-weight:600; }}
    .badge-info {{ background:#1e40af; color:#bfdbfe; }}
    .badge-phase {{ background:#065f46; color:#a7f3d0; }}
    .link-json {{ display:inline-block; margin:4px 0; padding:6px 14px; background:#1d4ed8;
                  color:#fff; border-radius:6px; text-decoration:none; font-size:.85em; }}
  </style>
</head>
<body>
  <div class="header">
    <h1>{title}</h1>
    <p><span class="badge badge-phase">{phase}</span>&nbsp;
       <span class="badge badge-info">{artifact_name}</span></p>
  </div>
  <div class="content">
    <div class="section">
      <div class="section-head"><h2>Artifact Data</h2></div>
      <table>{rows}</table>
    </div>
    <div class="section">
      <div class="section-head"><h2>Raw JSON</h2></div>
      <div style="padding:16px"><pre>{json_str}</pre></div>
    </div>
  </div>
</body>
</html>"""
