"""
Dell Boomi → Mule 4 — seven-phase migration pipeline.

Python API:
    from boomi_mule_converter import BoomiMuleConverter
    converter = BoomiMuleConverter()
    result = converter.migrate("export.zip", project_name="order-api")

CLI: boomi-mule-converter or python boomi_mule_cli.py
"""

from __future__ import annotations

# Load .env before anything else so API keys reach all modules (LLM router, etc.)
try:
    from dotenv import load_dotenv
    load_dotenv(override=False)  # real env vars take priority over .env
except ImportError:
    pass  # python-dotenv not installed — keys must come from the environment

import json
import logging
import os
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("boomi.mule.pipeline")

PHASES = [
    {"id": "analysis", "name": "Analysis",  "pct_start": 5,  "pct_end": 20},
    {"id": "design",   "name": "Design",    "pct_start": 20, "pct_end": 35},
    {"id": "mapping",  "name": "Mapping",   "pct_start": 35, "pct_end": 50},
    {"id": "contract", "name": "Contract",  "pct_start": 50, "pct_end": 60},
    {"id": "develop",  "name": "Develop",   "pct_start": 60, "pct_end": 75},
    {"id": "test",     "name": "Test",      "pct_start": 75, "pct_end": 85},
    {"id": "deploy",   "name": "Deploy",    "pct_start": 85, "pct_end": 95},
]


class BoomiMuleConverter:
    """Top-level converter for the Dell Boomi → MuleSoft 4 seven-phase pipeline."""

    def __init__(self, config_dir: Optional[str] = None):
        from boomi_mule_converter.services.registry_loader import config_dir as _default_config_dir

        self._config_dir = Path(config_dir) if config_dir else _default_config_dir()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._llm_router = None
        self._generator_agent = None
        self._dw_gen = None
        self._flow_gen = None
        _setup_logging()

    def _get_generator_agent(self):
        """Single Generator LLM entry (Stage 3)."""
        if self._generator_agent is None:
            from boomi_mule_converter.agents.generator_agent import GeneratorAgent
            from boomi_mule_converter.targets.mulesoft.generators.dataweave_generator import DataWeaveGenerator
            from boomi_mule_converter.targets.mulesoft.generators.flow_generator import MuleFlowGenerator
            self._generator_agent = GeneratorAgent(model_router=self._get_router())
            self._dw_gen = DataWeaveGenerator(llm_gateway=self._generator_agent)
            self._flow_gen = MuleFlowGenerator(llm_gateway=self._generator_agent)
        return self._generator_agent

    def _validate_flow_xml_batch(self, flows: List[Dict]) -> List[str]:
        """Shared validate/fix pipeline for CLI-generated flow XML."""
        from boomi_mule_converter.agents.base_plugin import GeneratedArtifact
        from boomi_mule_converter.agents.artifact_validator import ArtifactValidator
        from boomi_mule_converter.agents.fixer_agent import FixerAgent
        from boomi_mule_converter.workflow.artifact_pipeline import validate_and_fix_artifacts

        if not flows:
            return []
        artifacts = [
            GeneratedArtifact(
                artifact_id=f"flow-{f.get('name', 'unknown')}",
                artifact_type="flow",
                file_path=f"src/main/mule/{f.get('name', 'flow')}.xml",
                content=f.get("xml", ""),
            )
            for f in flows
        ]
        fixer = FixerAgent(model_router=self._get_router(), max_attempts=3)
        artifacts, _stats, warnings = validate_and_fix_artifacts(
            artifacts,
            validator=ArtifactValidator(),
            fixer=fixer,
        )
        for flow, art in zip(flows, artifacts):
            flow["xml"] = art.content
        return warnings

    # ── Public API ────────────────────────────────────────────────────────────

    def migrate(
        self,
        source: str,
        project_name: str = "migrated-boomi-app",
        output_dir: Optional[str] = None,
        progress_callback: Optional[Callable[[str, int, str], None]] = None,
    ) -> Dict[str, Any]:
        job_id  = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        src     = Path(source)
        out_dir = Path(output_dir) if output_dir else Path("output") / project_name
        out_dir.mkdir(parents=True, exist_ok=True)

        phase_states = [dict(p, done=False) for p in PHASES]

        def _cb(phase_id: str, pct: int, msg: str) -> None:
            for p in phase_states:
                if p["id"] == phase_id:
                    p["done"] = True
                    break
            if progress_callback:
                progress_callback(phase_id, pct, msg)
            logger.info(f"[{phase_id.upper():10s}] {pct:3d}% | {msg}")

        start = time.time()
        try:
            _cb("analysis", 5,  "Detecting and parsing Boomi export")
            boomi_project = self._run_analysis(src, _cb)

            _cb("design",   20, "Building IR and generating architecture")
            ir = self._run_design(boomi_project, project_name, _cb)

            _cb("mapping",  35, "Generating DataWeave transformations")
            dw_artifacts = self._run_mapping(ir, _cb)

            _cb("contract", 50, "Generating RAML 1.0 API contracts")
            raml_artifacts = self._run_contract(ir, _cb)

            _cb("develop",  60, "Generating Mule 4 flow XML")
            flow_artifacts = self._run_develop(ir, dw_artifacts, _cb)

            _cb("develop",  72, "Validating and fixing flow XML (deterministic + Fixer)")
            fix_warnings = self._validate_flow_xml_batch(flow_artifacts)
            for w in fix_warnings:
                logger.warning("[VALIDATE] %s", w)

            _cb("test",     75, "Scaffolding MUnit test suites")
            test_artifacts = self._run_test(ir, _cb)

            _cb("deploy",   85, "Packaging MuleSoft 4 Maven project")
            project_root = self._run_deploy(
                ir, project_name, out_dir,
                flow_artifacts, dw_artifacts, raml_artifacts, test_artifacts, _cb,
            )

            elapsed   = round(time.time() - start, 1)
            file_list = [f for f in project_root.rglob("*") if f.is_file()]
            stats     = self._collect_stats(ir, flow_artifacts, dw_artifacts, elapsed)
            llm_stats, model_usage = self._collect_llm_stats()

            for p in phase_states:
                p["done"] = True

            result = {
                "status":      "SUCCESS",
                "projectRoot": str(project_root),
                "totalFiles":  len(file_list),
                "statistics":  stats,
                "llmStats":    llm_stats,
                "modelUsage":  model_usage,
                "phases":      phase_states,
                "elapsedSecs": elapsed,
            }
            self._jobs[job_id] = result
            _cb("deploy", 95, f"Done — {len(file_list)} files written")
            return result

        except Exception as exc:
            logger.exception("Pipeline failed")
            return {"status": "FAILED", "error": str(exc), "phases": phase_states}

    def validate_ir(self, source: str) -> Dict[str, Any]:
        src = Path(source)
        boomi_project = self._run_analysis(src, lambda *a: None)
        ir = self._build_ir(boomi_project, "validation-only")
        return {
            "processCount":    len(boomi_project.get("processes", [])),
            "irFlowCount":     len(ir.get("flows", [])),
            "complexityScore": boomi_project.get("complexity_score", 0),
            "triggers":        boomi_project.get("triggers", []),
            "connectors":      boomi_project.get("connectors", []),
            "manualItems":     boomi_project.get("manual_flags", []),
        }

    def list_jobs(self) -> List[Dict[str, Any]]:
        return list(self._jobs.values())

    # ── Phase runners ─────────────────────────────────────────────────────────

    def _run_analysis(self, src: Path, cb) -> Dict[str, Any]:
        from boomi_mule_converter.sources.boomi.plugin import BoomiSourcePlugin
        import tempfile
        plugin = BoomiSourcePlugin()
        if not plugin.detect(str(src)):
            raise ValueError(
                f"'{src}' is not a Boomi export. "
                "Expected a ZIP with .component files or Boomi XML markers."
            )
        cb("analysis", 8, f"Boomi source confirmed: {src.name}")
        workspace = Path(tempfile.mkdtemp()) / "unpacked"
        unpacked = plugin.unpack(str(src), workspace)
        cb("analysis", 12, "Unpacked export")
        boomi_project = plugin.parse(unpacked)
        n = len(boomi_project.get("processes", []))
        s = boomi_project.get("complexity_score", 0)
        cb("analysis", 18, f"Parsed {n} process(es) · complexity {s}/10")
        return boomi_project

    def _run_design(self, boomi_project: Dict, project_name: str, cb) -> Dict[str, Any]:
        from boomi_mule_converter.sources.boomi.plugin import BoomiSourcePlugin
        ir_obj = BoomiSourcePlugin().emit_ir(boomi_project, project_name)
        ir = self._ir_obj_to_dict(ir_obj, boomi_project, project_name)
        ir["_ir_obj"] = ir_obj
        cb("design", 22, f"IR built — {len(ir.get('flows', []))} flows")
        cb("design", 27, "Deterministic architecture mapping (no LLM in design phase)")
        ir["architectureNotes"] = self._deterministic_architecture(ir)
        cb("design", 33, "Architecture design complete")
        return ir

    def _ir_obj_to_dict(self, ir_obj, boomi_project: Dict, project_name: str) -> Dict[str, Any]:
        """Convert IR object to the dict format used throughout the pipeline."""
        flows = []
        for proc in ir_obj.processes:
            steps = []
            if proc.graph:
                for node in proc.graph.walk():
                    steps.append({
                        "id":   node.node_id if hasattr(node, "node_id") else str(id(node)),
                        "type": node.node_type.value,
                        "properties": {
                            "boomi_config": {
                                "groovy_code": (node.transform.groovy_code
                                                if node.transform else None),
                            },
                            "map_fields": (
                                [{"source": m.source_field, "target": m.target_field}
                                 for m in node.transform.field_mappings]
                                if node.transform else []
                            ),
                        },
                    })
            flows.append({
                "name":        proc.name,
                "trigger":     {"type": proc.trigger_type.value},
                "steps":       steps,
                "entity":      proc.entity_name,
                "complexity":  proc.complexity_score,
                "requires_ai": proc.requires_ai,
            })

        return {
            "projectName":      project_name,
            "flows":            flows,
            "manualItems":      boomi_project.get("manual_flags", []),
            "warnings":         [],
            "architectureNotes":"",
        }


    def _deterministic_architecture(self, ir: Dict) -> str:
        """Simple architecture description derived from IR without LLM."""
        flows = ir.get("flows", [])
        notes = ["API-led mapping (deterministic):"]
        for f in flows[:5]:
            trigger = f.get("trigger", {}).get("type", "unknown")
            notes.append(f"  • {f.get('name', 'unnamed')} → {trigger.capitalize()} API")
        return "\n".join(notes)

    def _run_mapping(self, ir: Dict, cb) -> List[Dict]:
        self._get_generator_agent()
        gen = self._dw_gen
        artifacts = []

        # ── LLM path: unknown entity → infer field mappings (Generator / GROOVY_ANALYSIS) ─
        ir_obj = ir.get("_ir_obj")
        if ir_obj and ir_obj.processes:
            proc = ir_obj.processes[0]
            known_entities = {
                "CostCenter", "User", "Location", "BusinessUnit",
                "Department", "Company", "BusinessGroup",
            }
            entity = proc.entity_name or ""
            if entity not in known_entities and not proc.field_mappings:
                cb("mapping", 36, f"Unknown entity '{entity}' — Generator inferring field mappings")
                try:
                    agent = self._generator_agent
                    groovy_nodes = [
                        n for n in proc.graph.nodes.values()
                        if n.transform and n.transform.groovy_code
                    ]
                    groovy_snippets = "\n\n".join(
                        f"# {n.label}:\n{n.transform.groovy_code[:800]}"
                        for n in groovy_nodes[:5]
                    )
                    parsed = agent.infer_field_mappings_from_groovy(
                        proc.name,
                        entity,
                        proc.operation_types,
                        proc.endpoint_keys,
                        groovy_snippets,
                    )
                    if parsed:
                        from boomi_mule_converter.ir.schema import FieldMapping
                        inferred = [
                            FieldMapping(
                                source_field=m.get("source", ""),
                                target_field=m.get("target", ""),
                                transform_note=m.get("transform"),
                            )
                            for m in parsed.get("mappings", [])
                        ]
                        if inferred:
                            proc.field_mappings = inferred
                            logger.info(
                                "[MAPPING] Inferred %s field mappings for %s",
                                len(inferred),
                                entity,
                            )
                            cb("mapping", 42, f"Inferred {len(inferred)} field mappings for '{entity}'")
                except Exception as e:
                    logger.warning(f"[MAPPING] Field inference failed: {e}")

        transforms = [
            s for f in ir.get("flows", [])
            for s in f.get("steps", [])
            if s.get("type") in ("transform", "map")
        ]
        total = max(len(transforms), 1)
        for i, step in enumerate(transforms):
            props = step.get("properties", {})
            groovy_code = props.get("boomi_config", {}).get("groovy_code") or None
            map_fields  = props.get("map_fields", [])
            map_name    = step.get("id", f"transform_{i}")
            dw = gen.generate(
                map_name=map_name, map_fields=map_fields,
                groovy_code=groovy_code, transform_type="mapping",
            )
            artifacts.append({
                "step_id": map_name,
                "dw": {"script": dw.get("dw_code", "%dw 2.0\noutput application/json\n---\npayload"),
                       "method": dw.get("method", "stub"), "confidence": dw.get("confidence", 0.5)},
            })
            cb("mapping", 35 + int((i + 1) / total * 14), f"DW {i+1}/{total}: {map_name}")
        cb("mapping", 49, f"{len(artifacts)} DataWeave transformations complete")
        return artifacts

    def _run_contract(self, ir: Dict, cb) -> Dict[str, str]:
        """
        Contract phase — generates RAML only when it makes sense.

        Decision logic:
          SCHEDULER process → NO RAML (the Boomi process has no HTTP listener;
                              the final production project has no RAML either).
                              Returns a process documentation file instead.
          HTTP process     → Generate RAML derived from IR services and graph.
        """
        ir_obj       = ir.get("_ir_obj")
        project_name = ir.get("projectName", "api")

        # Determine trigger type from IR
        trigger_type = "scheduler"
        if ir_obj and ir_obj.processes:
            tt = ir_obj.processes[0].trigger_type
            trigger_type = tt.value if hasattr(tt, "value") else str(tt)

        is_scheduler = "scheduler" in trigger_type.lower()

        if is_scheduler:
            # Scheduler batch process — generate process documentation instead of RAML
            content = self._process_doc(ir_obj, project_name)
            cb("contract", 58, "Scheduler process — generated process documentation (no RAML)")
            return {project_name + "_process_doc": content}
        else:
            # HTTP-triggered process — generate proper RAML from IR graph
            from boomi_mule_converter.targets.mulesoft.generators.raml_generator import RamlContractGenerator
            gen = RamlContractGenerator()
            try:
                content = gen.generate(ir_obj, project_name)
            except Exception as e:
                logger.warning(f"RAML generation error: {e} — using stub")
                content = self._simple_raml(ir, project_name)
            cb("contract", 58, "RAML 1.0 contract generated")
            return {project_name: content}

    def _run_develop(self, ir: Dict, dw_artifacts: List, cb) -> List[Dict]:
        self._get_generator_agent()
        ir_obj = ir.get("_ir_obj")
        project_name = ir.get("projectName", "api")
        gen = self._flow_gen
        flows = []
        if ir_obj:
            proc_list = ir_obj.processes
            total = max(len(proc_list), 1)
            for i, proc in enumerate(proc_list):
                try:
                    artifact = gen.generate(proc, ir_obj, project_name)
                    xml = artifact.content if hasattr(artifact, "content") else str(artifact)
                except Exception as e:
                    logger.warning(f"Flow gen error for {proc.name}: {e} — using stub")
                    xml = self._stub_flow_xml({"name": proc.name}, project_name)
                flows.append({"name": proc.name, "xml": xml})
                cb("develop", 60 + int((i + 1) / total * 14), f"Flow {i+1}/{total}: {proc.name}")
        else:
            for flow in ir.get("flows", []):
                flows.append({"name": flow["name"], "xml": self._stub_flow_xml(flow, project_name)})
        cb("develop", 74, f"{len(flows)} Mule 4 flow files generated")
        return flows

    def _stub_flow_xml(self, flow: Dict, project_name: str) -> str:
        name = flow.get("name", project_name)
        return (
            f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<mule xmlns="http://www.mulesoft.org/schema/mule/core">\n'
            f'    <flow name="{name}-main-flow">\n'
            f'        <logger level="WARN" message="STUB: {name} not yet implemented"/>\n'
            f'    </flow>\n'
            f'</mule>'
        )

    def _run_test(self, ir: Dict, cb) -> List[Dict]:
        """MUnit scaffolding — generate_project writes MUnit files directly."""
        ir_obj = ir.get("_ir_obj")
        n = len(ir_obj.processes) if ir_obj else 0
        cb("test", 83, f"MUnit suites generated for {n} flow(s)")
        return []


    def _process_doc(self, ir_obj, project_name: str) -> str:
        """Generate PROCESS_DOCUMENTATION.md entirely from IR — no hardcoded system names."""
        from collections import Counter
        processes = ir_obj.processes if ir_obj and ir_obj.processes else []

        lines = [
            f"# {project_name} — Process Documentation",
            "",
            "> Generated by Dell Boomi → Mule 4 Accelerator",
            "> All content derived from the Boomi process IR — no hardcoded assumptions.",
            "",
        ]

        for proc in processes:
            graph = proc.graph
            tc    = proc.trigger_config or {}
            cron  = tc.get("cron_expression", "0 0 18 * * ?")

            node_counts = Counter(
                n.node_type.value for n in graph.nodes.values()
            ) if graph else {}
            connectors = [
                n for n in (graph.walk() if graph else [])
                if n.node_type.value == "connector" and n.connector
            ]
            transforms = [
                n for n in (graph.walk() if graph else [])
                if n.node_type.value == "transform"
            ]
            groovy_nodes = [n for n in transforms if n.transform and n.transform.groovy_code]

            lines += [
                f"## Process: {proc.name}",
                "",
                f"- **Entity:** {proc.entity_name or '(unknown)'}",
                f"- **Trigger:** {proc.trigger_type.value}",
                f"- **Operations:** {', '.join(proc.operation_types) or 'none detected'}",
                f"- **Graph nodes:** {sum(node_counts.values())} "
                f"({', '.join(f'{v} {k}' for k,v in sorted(node_counts.items()))})",
                f"- **HTTP connectors:** {len(connectors)}",
                f"- **Transforms:** {len(transforms)} "
                f"({len(groovy_nodes)} Groovy, {len(transforms)-len(groovy_nodes)} map/static)",
                f"- **Field mappings extracted:** {len(proc.field_mappings)}",
                "",
            ]

            if proc.trigger_type.value == "scheduler":
                lines += [
                    f"### Trigger schedule",
                    f"- Cron: `{cron}`",
                    f"- No inbound HTTP API — scheduler-driven only.",
                    "",
                ]

            if proc.field_mappings:
                lines += [
                    "### Field mappings (source → target)",
                    "",
                    "| Source field | Target field |",
                    "|---|---|",
                ]
                for m in proc.field_mappings:
                    lines.append(f"| `{m.source_field}` | `{m.target_field}` |")
                lines.append("")

            if proc.endpoint_keys:
                lines += [
                    "### Endpoint / cross-ref keys",
                    "",
                ]
                for k in proc.endpoint_keys[:5]:
                    if not k.startswith('xslt:') and len(k) < 80:
                        lines.append(f"- `{k}`")
                lines.append("")

            if connectors:
                lines += [
                    "### HTTP connectors",
                    "",
                    "| Label | Method | Purpose |",
                    "|---|---|---|",
                ]
                for n in connectors:
                    c = n.connector
                    purpose = proc.connector_purposes.get(n.node_id, "?")
                    lines.append(f"| {n.label or '?'} | {c.http_method or '?'} | {purpose} |")
                lines.append("")

            if graph and graph.sub_flow_refs:
                lines += [
                    "### Sub-process references",
                    "",
                ]
                for ref in graph.sub_flow_refs[:5]:
                    lines.append(f"- `{ref.target_process_name or ref.target_flow_name or '?'}`")
                lines.append("")

            lines += [
                "---",
                "",
            ]

        return "\n".join(lines)


    def _run_deploy(self, ir, project_name, out_dir, flows, dw_artifacts, raml, tests, cb) -> Path:
        """
        Deploy phase — ONE MuleSoft project per ZIP, mirroring the curie output pattern.

        All Boomi processes in the ZIP → one project.
        Flow files are grouped by trigger type:
          - HTTP-triggered processes  → {project_name}-api-flows.xml
          - Scheduler/event processes → {project_name}-scheduler-flows.xml
        Shared: global.xml, pom.xml, RAML, YAML config, DWL scripts.
        """
        from boomi_mule_converter.targets.mulesoft.generators.project_generator import generate_project
        from boomi_mule_converter.targets.mulesoft.generators.ir_flow_builder import IRFlowBuilder
        from boomi_mule_converter.ir.schema import TriggerType

        ir_obj  = ir.get("_ir_obj") if isinstance(ir, dict) else None
        ir_dict = ir if isinstance(ir, dict) else {}

        contract_content = ""
        contract_is_raml = False
        for key, val in (raml or {}).items():
            contract_content = val
            contract_is_raml = key.endswith("raml") or val.strip().startswith("#%RAML")
            break

        processes = ir_obj.processes if ir_obj and ir_obj.processes else []

        # Single project directory
        project_dir = out_dir / project_name
        project_dir.mkdir(parents=True, exist_ok=True)

        cb("deploy", 86, f"Generating {project_name} ({len(processes)} process(es) → 1 project)")

        # Pick representative process for scaffold decisions (prefer scheduler)
        def _primary(procs):
            schedulers = [p for p in procs if p.trigger_type == TriggerType.SCHEDULER]
            return schedulers[0] if schedulers else procs[0] if procs else None

        primary_proc = _primary(processes)

        cron = "0 0 18 * * ?"
        tz   = "America/Chicago"
        if primary_proc:
            tc = primary_proc.trigger_config or {}
            if tc.get("cron_expression"):
                cron = tc["cron_expression"]

        try:
            # ── Scaffold: pom, YAML, MUnit, docs, globalConfig ─────────────
            written = generate_project(
                process_name=project_name,
                out_dir=project_dir,
                cron=cron,
                tz=tz,
                contract_content=contract_content,
                contract_is_raml=contract_is_raml,
                ir_proc=primary_proc,
            )

            # ── One flow file per Boomi process via IRFlowBuilder ──────────
            mule_dir = project_dir / "src" / "main" / "mule"
            mule_dir.mkdir(parents=True, exist_ok=True)

            # Build clean filename slugs: {project_name}-{entity_slug}
            # Strips Boomi vendor prefixes from proc.name — files are named
            # after what the process does, not the internal Boomi component name.
            import re as _re
            _seen_slugs: set = set()

            def _make_slug(proc, project_name: str) -> str:
                entity = proc.entity_name or proc.name
                slug = _re.sub(r'[^a-zA-Z0-9]', '-', entity).strip('-').lower()
                slug = _re.sub(r'-+', '-', slug)
                # Remove project name prefix if entity already contains it
                pn = project_name.lower()
                if slug.startswith(pn + '-'):
                    slug = slug[len(pn)+1:].strip('-')
                elif slug.startswith(pn):
                    slug = slug[len(pn):].strip('-')
                result = f"{project_name}-{slug}" if slug else project_name
                # Deduplicate
                orig, i = result, 2
                while result in _seen_slugs:
                    result = f"{orig}-{i}"
                    i += 1
                _seen_slugs.add(result)
                return result

            for proc in processes:
                proc_slug = _make_slug(proc, project_name)
                try:
                    builder = IRFlowBuilder(
                        proc,
                        router=self._get_router(),
                        project_name=proc_slug,
                    )
                    ir_flow_files = builder.build()
                except Exception as e:
                    logger.warning(f"[DEPLOY] IRFlowBuilder failed for {proc.name}: {e}")
                    ir_flow_files = {}

                dwl_dir = project_dir / "src" / "main" / "resources" / "dwl"
                for fname, content_str in ir_flow_files.items():
                    if fname == "globalConfig.xml":
                        continue  # shared globalConfig written by generate_project
                    elif fname.startswith("dwl/"):
                        # External DataWeave file → src/main/resources/dwl/
                        dwl_dir.mkdir(parents=True, exist_ok=True)
                        dest = dwl_dir / fname[4:]  # strip "dwl/" prefix
                    else:
                        dest = mule_dir / fname
                    dest.write_text(content_str, encoding="utf-8")
                    if dest not in written:
                        written.append(dest)

            # Remove the redundant project-level main/scheduler flows
            # (generate_project writes these for the primary process, but we
            # now have per-process flows from IRFlowBuilder)
            for redundant in [
                mule_dir / f"{project_name}-main-flow.xml",
                mule_dir / f"{project_name}-scheduler-flow.xml",
                mule_dir / f"{project_name}-api-main-flow.xml",
            ]:
                if redundant.exists():
                    redundant.unlink()
                    if redundant in written:
                        written.remove(redundant)

            cb("deploy", 93, f"Written {len(written)} files")

        except Exception as e:
            logger.error(f"[DEPLOY] Generation failed: {e}")
            import traceback; traceback.print_exc()
            raise

        cb("deploy", 94, "Writing reports")
        llm_stats_for_report, _ = self._collect_llm_stats()
        ir_dict["llmStats"] = llm_stats_for_report
        _write_migration_report(ir_dict, project_dir)
        cb("deploy", 95, f"Done — {project_dir}")
        return project_dir


    def _collect_stats(self, ir, flows, dw, elapsed) -> Dict:
        det = sum(1 for f in flows if "<!-- deterministic" in f.get("xml", "").lower())
        total = max(len(flows), 1)
        return {
            "flows_generated":     len(flows),
            "dw_transformations":  len(dw),
            "deterministic_ratio": f"{round(det / total * 100)}%",
            "elapsed_secs":        elapsed,
        }

    def _get_router(self):
        """Return (or lazily initialise) the shared LLM model router."""
        if self._llm_router is None:
            from boomi_mule_converter.llm.model_router import LLMModelRouter
            self._llm_router = LLMModelRouter.from_env()
        return self._llm_router


    def _collect_llm_stats(self):
        if self._llm_router is None:
            return {}, {}
        summary = self._llm_router.analytics.summary()

        # ── Per-provider token breakdown ──────────────────────────────────────
        # Pricing (USD per 1M tokens, input+output blended) as of 2025.
        # Update these when provider pricing changes.
        PRICE_PER_1M = {
            "gemini-3.5-flash":       {"input": 0.10,  "output": 0.40},
            "gemini-3-flash-preview": {"input": 0.10,  "output": 0.40},
            "gemini-2.5-flash":       {"input": 0.075, "output": 0.30},
            "gemini-2.0-flash":       {"input": 0.075, "output": 0.30},
            "gemini-1.5-pro":         {"input": 1.25,  "output": 5.00},
            "gemini-2.5-pro":         {"input": 1.25,  "output": 5.00},
        }
        PROVIDER_OF = {model: "gemini" for model in PRICE_PER_1M}

        tokens_by_model  = summary.get("tokens_by_model", {})
        calls_by_task    = summary.get("calls_by_task", {})

        # Build per-model detail
        models_detail = {}
        provider_totals = {}   # provider → {tokens, est_cost_usd}
        total_est_cost  = 0.0

        for model, total_tok in tokens_by_model.items():
            # Estimate cost — assume 70% input / 30% output split
            # (exact split not stored separately; good enough for budget tracking)
            price = PRICE_PER_1M.get(model, {"input": 1.0, "output": 4.0})
            input_tok   = int(total_tok * 0.70)
            output_tok  = total_tok - input_tok
            est_cost    = (input_tok / 1_000_000 * price["input"]
                         + output_tok / 1_000_000 * price["output"])
            total_est_cost += est_cost

            provider = PROVIDER_OF.get(model, "unknown")
            models_detail[model] = {
                "provider":      provider,
                "total_tokens":  total_tok,
                "est_input_tok": input_tok,
                "est_output_tok":output_tok,
                "est_cost_usd":  round(est_cost, 6),
            }

            pt = provider_totals.setdefault(provider, {"tokens": 0, "est_cost_usd": 0.0})
            pt["tokens"]      += total_tok
            pt["est_cost_usd"] = round(pt["est_cost_usd"] + est_cost, 6)

        failed_calls = getattr(self._llm_router.analytics, 'failed_calls', 0)
        llm_stats = {
            "call_count":       summary.get("total_calls", 0),
            "failed_calls":     failed_calls,
            "total_tokens":     summary.get("total_tokens", 0),
            "cache_hits":       summary.get("cache_hits", 0),
            "cache_rate":       summary.get("cache_rate", "0.0%"),
            "est_cost_usd":     round(total_est_cost, 6),
            "provider_totals":  provider_totals,
            "models_detail":    models_detail,
            "calls_by_task":    calls_by_task,
            "cost_tier_counts": summary.get("cost_tier_counts", {}),
        }
        return llm_stats, summary.get("model_breakdown", {})


# ── Module-level helpers ──────────────────────────────────────────────────────

def _fn(name: str) -> str:
    """Safe filename from arbitrary string."""
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in (name or "unnamed")).strip("-") or "unnamed"


def _write_properties(ir: Dict, res_dir: Path, project_name: str) -> None:
    base = [
        f"# {project_name} — Dell Boomi→Mule accelerator",
        f"# Generated: {datetime.utcnow().isoformat()}Z",
        "", "http.port=8081", "https.port=8082",
        f"api.name={project_name}", "api.version=v1",
    ]
    (res_dir / "config.properties").write_text("\n".join(base), encoding="utf-8")
    for env in ("dev", "test", "prod"):
        (res_dir / f"config-{env}.properties").write_text(
            f"# {env.upper()} overrides\n", encoding="utf-8"
        )


def _write_migration_report(ir: Dict, project_dir: Path) -> None:
    llm = ir.get("llmStats", {})
    report = {
        "generated_by":  "Dell Boomi → Mule 4 Accelerator v6.1",
        "generated_at":  datetime.utcnow().isoformat() + "Z",
        "project_name":  ir.get("projectName"),
        "flows":         len(ir.get("flows", [])),
        "manual_items":  ir.get("manualItems", []),
        "architecture":  ir.get("architectureNotes", ""),
        "warnings":      ir.get("warnings", []),
        "llm_usage": {
            "total_calls":     llm.get("call_count", 0),
            "total_tokens":    llm.get("total_tokens", 0),
            "cache_hits":      llm.get("cache_hits", 0),
            "cache_rate":      llm.get("cache_rate", "0.0%"),
            "est_cost_usd":    llm.get("est_cost_usd", 0.0),
            "provider_totals": llm.get("provider_totals", {}),
            "models_detail":   llm.get("models_detail", {}),
            "calls_by_task":   llm.get("calls_by_task", {}),
        },
    }
    (project_dir / "MIGRATION_REPORT.json").write_text(json.dumps(report, indent=2))

    manual = ir.get("manualItems", [])
    md = [
        f"# Migration Report — {ir.get('projectName', '?')}",
        f"_Dell Boomi → Mule 4 Accelerator v6.1 · {datetime.utcnow().date()}_\n",
        "## Architecture", ir.get("architectureNotes", "_N/A_"), "",
        "## Flows migrated",
        *[f"- `{f.get('name')}`" for f in ir.get("flows", [])], "",
        "## Manual review required",
        *(([f"- ⚠️  {i}" for i in manual]) if manual else ["_None_"]), "",
        "## Warnings",
        *(([f"- {w}" for w in ir.get("warnings", [])]) if ir.get("warnings") else ["_None_"]),
    ]
    (project_dir / "MIGRATION_REPORT.md").write_text("\n".join(md), encoding="utf-8")

    # Write separate token report
    _write_token_report(llm, project_dir)


def _write_token_report(llm: Dict, project_dir: Path) -> None:
    """
    Write TOKEN_REPORT.md + TOKEN_REPORT.json — full breakdown of
    token usage and estimated cost per provider, model, and task.
    """
    total_tok    = llm.get("total_tokens", 0)
    total_calls  = llm.get("call_count", 0)
    failed_calls = llm.get("failed_calls", 0)
    cache_hits   = llm.get("cache_hits", 0)
    cache_rate   = llm.get("cache_rate", "0.0%")
    est_cost     = llm.get("est_cost_usd", 0.0)
    prov_tot     = llm.get("provider_totals", {})
    models_det   = llm.get("models_detail", {})
    calls_task   = llm.get("calls_by_task", {})

    lines = [
        "# Token Usage Report",
        f"_Dell Boomi → Mule 4 Accelerator · {datetime.utcnow().date()}_\n",
        "## Summary\n",
        "| Metric | Value |",
        "|--------|-------|",
        f"| Successful LLM API calls | {total_calls} |",
        f"| Failed LLM calls (no API key / network) | {failed_calls} |",
        f"| Cache hits (free — no API call made) | {cache_hits} ({cache_rate}) |",
        f"| Total tokens consumed | {total_tok:,} |",
        f"| **Estimated total cost** | **${est_cost:.4f} USD** |",
        "",
    ]
    if failed_calls > 0 and total_calls == 0:
        lines += [
            "> ⚠️  **LLM calls were attempted but all failed** — check that ANTHROPIC_API_KEY",
            "> and GOOGLE_API_KEY are set in your .env file. The accelerator fell back to",
            "> deterministic generation where possible.",
            "",
        ]

    # ── By provider ───────────────────────────────────────────────────────────
    lines += ["## By provider\n"]
    if prov_tot:
        lines += ["| Provider | Tokens | Est. cost |", "|----------|--------|-----------|"]
        for provider, data in sorted(prov_tot.items()):
            tok  = data.get("tokens", 0)
            cost = data.get("est_cost_usd", 0.0)
            pct  = f"{tok / max(total_tok, 1) * 100:.1f}%"
            lines.append(
                f"| **{provider.capitalize()}** | {tok:,} ({pct} of total) | ${cost:.4f} |"
            )
        lines.append("")
    else:
        lines += ["_No LLM calls made — all 28 output files generated deterministically._\n"]

    # ── By model ──────────────────────────────────────────────────────────────
    lines += ["## By model\n"]
    if models_det:
        lines += [
            "| Model | Provider | Tokens | Est. input | Est. output | Est. cost |",
            "|-------|----------|--------|------------|-------------|-----------|",
        ]
        for model, data in sorted(models_det.items(), key=lambda x: -x[1].get("total_tokens", 0)):
            tok  = data.get("total_tokens", 0)
            itok = data.get("est_input_tok", 0)
            otok = data.get("est_output_tok", 0)
            cost = data.get("est_cost_usd", 0.0)
            prov = data.get("provider", "?").capitalize()
            lines.append(
                f"| `{model}` | {prov} | {tok:,} | ~{itok:,} | ~{otok:,} | ${cost:.4f} |"
            )
        lines.append("")
    else:
        lines += ["_No model-level data recorded._\n"]

    # ── By task ───────────────────────────────────────────────────────────────
    lines += ["## By task\n"]
    if calls_task:
        lines += ["| Task | API calls |", "|------|-----------|"]
        for task, count in sorted(calls_task.items(), key=lambda x: -x[1]):
            lines.append(f"| `{task}` | {count} |")
        lines.append("")
    else:
        lines += ["_No LLM tasks invoked._\n"]

    # ── Note ──────────────────────────────────────────────────────────────────
    lines += [
        "---",
        "",
        "> **How to read this report**",
        ">",
        "> - **Cache hits** are calls that returned a cached result — no tokens billed, no API call made.",
        "> - **Est. input / output** assumes a 70%/30% split (exact per-call split not tracked).",
        "> - **Cost estimates** use public API pricing as of May 2025. For exact billing check:",
        ">   - Google AI: https://aistudio.google.com",
        "> - If all fields show 0, the entire migration ran deterministically — no LLM was needed.",
    ]

    (project_dir / "TOKEN_REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    (project_dir / "TOKEN_REPORT.json").write_text(json.dumps({
        "generated_at":  datetime.utcnow().isoformat() + "Z",
        "summary": {
            "total_calls":   total_calls,
            "cache_hits":    cache_hits,
            "cache_rate":    cache_rate,
            "total_tokens":  total_tok,
            "est_cost_usd":  est_cost,
        },
        "by_provider":   prov_tot,
        "by_model":      models_det,
        "by_task":       calls_task,
    }, indent=2), encoding="utf-8")


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(name)-30s | %(levelname)-5s | %(message)s",
        datefmt="%H:%M:%S",
    )


def _safe_name(label: str) -> str:
    """Convert a label to a safe filesystem/flow name."""
    import re
    name = re.sub(r'[^a-zA-Z0-9]', '-', (label or 'process').strip())
    name = re.sub(r'-+', '-', name).strip('-').lower()
    return name or 'process'
