"""
Dell Boomi → Mule 4 — Boomi Source Adapter Plugin
Implements SourceAdapterPlugin for Dell Boomi (Boomi Integration) projects.

Supports:
  - Boomi component export folders (.component XML files)
  - Boomi packaged components (.zip with component files)
  - Multi-process Boomi integrations

Pipeline: detect → unpack → parse → emit_ir
All deterministic. LLM routing happens in GeneratorAgent, not here.
"""
from __future__ import annotations

import json
import logging
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("boomi.mule.boomi.plugin")

# ── Import core contracts (from dell-boomi-mule-accelerator) ────────────────────────────────
# These imports work when dell-boomi-mule-accelerator is installed in the same env.
# In standalone mode, copy core/ into the project root.
try:
    from boomi_mule_converter.agents.base_plugin import (
        SourceAdapterPlugin, UnpackResult, GeneratedArtifact
    )
    from boomi_mule_converter.ir.schema import (
        IntermediateRepresentation, Provenance, SolutionModel,
        ProcessModel, StepModel, TransformationModel, EndpointModel,
        ServiceModel, DeploymentModel, GovernanceModel, GenerationHints,
        ConfidenceModel, ArchitectureStyle, ServiceTier, Protocol,
        TransformType, TriggerType, MigrationMode, ErrorHandlerModel,
        # v2 graph types
        ProcessGraph, StepNode, FlowEdge,
        NodeType, EdgeType, ExitContext, CacheOperation,
        ConnectorConfig, TransformConfig, DecisionConfig, BranchConfig,
        ForEachConfig, TryCatchConfig, CacheConfig, SetVariableConfig, FlowRefConfig,
    )
except ImportError:
    from abc import ABC, abstractmethod
    from dataclasses import dataclass as _dc, field as _f
    SourceAdapterPlugin = object

from boomi_mule_converter.sources.boomi.parser.process_parser import (
    BoomiProcessParser, BoomiProcess, BoomiShape, BoomiProject
)
from boomi_mule_converter.sources.boomi.registry.shape_registry import BoomiShapeRegistry


class BoomiSourcePlugin(SourceAdapterPlugin):
    """
    Source adapter for Dell Boomi (Boomi Integration) projects.
    
    Handles:
      - .component XML process files (Boomi native export)
      - ZIP archives containing component files
      - Boomi project folder structures
    
    Emits canonical IR from Boomi process definitions.
    """

    BOOMI_INDICATORS = [
        ".component",
        "boomi.com",
        "<bns:Process",
        "<Process ",
        "shapeType=",
        "componentId=",
        "com.boomi",
        "dell.boomi",
        "connector.http",
        "processProperty",
    ]

    def __init__(self, shape_registry: BoomiShapeRegistry = None):
        self._parser   = BoomiProcessParser()
        self._registry = shape_registry or BoomiShapeRegistry()

    # ── Plugin identity ───────────────────────────────────────────────────────

    @property
    def plugin_id(self) -> str:
        return "boomi"

    @property
    def plugin_name(self) -> str:
        return "Dell Boomi Integration"

    @property
    def supported_source_types(self) -> List[str]:
        return [".component", ".zip", ".bom"]

    def plugin_version(self) -> str:
        return "1.0.0"

    # ── detect ────────────────────────────────────────────────────────────────

    def detect(self, package_path: Path) -> bool:
        """Return True if the package looks like a Boomi project."""
        package_path = Path(package_path)

        if package_path.is_file():
            if package_path.suffix == ".component":
                return True
            if package_path.suffix == ".zip":
                return self._check_zip_for_boomi(package_path)
            # Check XML file content
            if package_path.suffix in (".xml", ".txt"):
                return self._content_has_boomi_markers(package_path.read_text(errors="ignore"))

        elif package_path.is_dir():
            # Check for .component files anywhere in the tree
            components = list(package_path.rglob("*.component"))
            if components:
                return True
            # Check XML files for Boomi markers
            candidate_files = (
                list(package_path.rglob("*.xml"))[:10] +
                list(package_path.rglob("*.txt"))[:10]
            )
            for xml_f in candidate_files:
                try:
                    c = xml_f.read_text(errors="ignore")
                    if self._content_has_boomi_markers(c):
                        return True
                except Exception:
                    continue

        return False

    def _check_zip_for_boomi(self, zip_path: Path) -> bool:
        """
        Detect Boomi exports inside a ZIP.
        Boomi uses these extensions depending on export method:
          .component — native export (most explicit)
          .xml       — some export tools
          .txt       — AtomSphere Packaged Component export (most common)
        All formats contain identical XML: <Component xmlns:bns="http://api.platform.boomi.com/"
        """
        BOOMI_EXTENSIONS = (".component", ".xml", ".txt")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = zf.namelist()
                if any(n.endswith(".component") for n in names):
                    return True
                for name in names[:40]:
                    if any(name.endswith(ext) for ext in BOOMI_EXTENSIONS):
                        try:
                            c = zf.read(name).decode("utf-8", errors="ignore")
                            if self._content_has_boomi_markers(c):
                                return True
                        except Exception:
                            continue
        except Exception:
            pass
        return False

    def _content_has_boomi_markers(self, content: str) -> bool:
        hits = sum(1 for marker in self.BOOMI_INDICATORS if marker in content)
        return hits >= 2   # at least 2 indicators for confidence

    # ── unpack ────────────────────────────────────────────────────────────────

    def unpack(self, package_path: Path, workspace: Path) -> "UnpackResult":
        """Extract Boomi package to workspace directory."""
        package_path = Path(package_path)
        workspace    = Path(workspace)
        workspace.mkdir(parents=True, exist_ok=True)

        inventory = []

        if package_path.is_file() and package_path.suffix == ".zip":
            with zipfile.ZipFile(package_path) as zf:
                zf.extractall(workspace)
                inventory = zf.namelist()
            logger.info(f"[BOOMI UNPACK] Extracted {len(inventory)} files from ZIP")
            source_type = "boomi_zip"

        elif package_path.is_file() and package_path.suffix == ".component":
            dest = workspace / package_path.name
            shutil.copy2(package_path, dest)
            inventory = [package_path.name]
            source_type = "boomi_component"

        elif package_path.is_dir():
            ws_resolved = workspace.resolve()
            for src in package_path.rglob("*"):
                if src.is_file():
                    # Skip files that are already inside the workspace (avoid infinite copy)
                    try:
                        src.resolve().relative_to(ws_resolved)
                        continue  # inside workspace — skip
                    except ValueError:
                        pass
                    rel  = src.relative_to(package_path)
                    dest = workspace / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dest)
                    inventory.append(str(rel))
            source_type = "boomi_folder"
        else:
            raise ValueError(f"Cannot unpack: {package_path}")

        return UnpackResult(
            workspace=workspace,
            file_inventory=inventory,
            source_type=source_type,
            metadata={"original_path": str(package_path)},
        )

    # ── parse ─────────────────────────────────────────────────────────────────

    def parse(self, unpacked: "UnpackResult") -> Dict[str, Any]:
        """Parse all Boomi component files into a raw project model."""
        workspace = Path(unpacked.workspace)
        project   = self._parser.parse_directory(workspace)

        logger.info(
            f"[BOOMI PARSE] Parsed {len(project.processes)} processes "
            f"from {unpacked.source_type}"
        )

        # Aggregate metadata across all processes
        all_shapes = [s for p in project.processes for s in p.shapes]
        complexity_info = self._registry.score_complexity(
            [{"type": s.shape_type} for s in all_shapes]
        )

        connectors = list({
            s.config.get("connector_type", "")
            for s in all_shapes
            if s.shape_type == "connector" and s.config.get("connector_type")
        })

        triggers = list({p.trigger_type for p in project.processes})

        manual_flags = [
            f"{p.name}: {s.name} ({s.shape_type})"
            for p in project.processes
            for s in p.shapes
            if self._registry.lookup(s.shape_type).manual_flag
        ]

        groovy_count = sum(1 for s in all_shapes if s.groovy_code)
        doc_cache_count = sum(1 for p in project.processes if p.has_doc_cache)

        return {
            "source_type":        "boomi",
            "project_name":       project.project_name,
            "processes":          project.processes,
            "shared_props":       project.shared_props,
            "connection_configs": project.connection_configs,
            # v2: enriched metadata used by pipeline phases
            "complexity_score":   complexity_info["overall"],
            "complexity_detail":  complexity_info,
            "connectors":         connectors,
            "triggers":           triggers,
            "manual_flags":       manual_flags,
            "groovy_count":       groovy_count,
            "doc_cache_count":    doc_cache_count,
            "process_count":      len(project.processes),
        }

    # ── emit_ir ───────────────────────────────────────────────────────────────


    def emit_ir(self, raw_project: Dict[str, Any], solution_name: str) -> "IntermediateRepresentation":
        """
        Convert raw Boomi project → canonical IR v2 (graph-aware).
        This is the ONLY place where Boomi-specific knowledge touches the IR.

        Key v2 changes vs v1:
          - Builds ProcessGraph (nodes + edges) instead of List[StepModel]
          - Every shape becomes a typed StepNode with a specific config object
          - Every dragpoint becomes a typed FlowEdge with EdgeType
          - Shared state (doc caches) become first-class ObjectStore configs
          - Try/catch split, branch arms, decision true/false all become typed edges
        """
        processes = raw_project.get("processes", [])
        project_name = raw_project.get("project_name", solution_name)

        logger.info(f"[BOOMI IR v2] Emitting graph-aware IR for {len(processes)} process(es)")

        ir_processes, ir_transforms, ir_endpoints, ir_services = [], [], [], []
        confidence_per_process = {}
        manual_items = []
        seen_endpoints: Dict[str, str] = {}

        for boomi_proc in processes:
            complexity_info = self._registry.score_complexity(
                [{"type": s.shape_type} for s in boomi_proc.shapes]
            )
            complexity_score = complexity_info["overall"]
            requires_ai      = complexity_info["requires_ai"]

            # ── Build ProcessGraph ───────────────────────────────────────────
            graph = ProcessGraph()

            # Build shape_id → node_id mapping first (for edge construction)
            shape_to_node: Dict[str, str] = {}
            seen_caches:   Dict[str, CacheConfig] = {}

            # Pass 1: Create nodes from shapes
            for shape in boomi_proc.shapes:
                node = self._shape_to_node(shape, ir_transforms, boomi_proc.process_id)
                graph.nodes[node.node_id] = node
                shape_to_node[shape.shape_id] = node.node_id

                # Collect Object Stores from cache shapes
                if node.cache_op and node.cache_op.cache_id:
                    cid = node.cache_op.cache_id
                    if cid not in seen_caches:
                        seen_caches[cid] = CacheConfig(
                            cache_id=cid,
                            operation=CacheOperation.LOAD,
                            os_name=f"os_{cid[:8]}",
                        )
                        graph.object_stores.append(seen_caches[cid])

                # Collect sub-flow refs
                if node.flow_ref and node.flow_ref.target_process_name:
                    graph.sub_flow_refs.append(node.flow_ref)

                # Track entry / exit nodes
                if shape.raw_type == "start":
                    graph.entry_node = node.node_id
                if shape.raw_type == "stop":
                    graph.exit_nodes.append(node.node_id)

                # Manual review items
                mapping = self._registry.lookup(shape.shape_type)
                if mapping.manual_flag:
                    manual_items.append({
                        "item_type":  "shape",
                        "item_name":  shape.name or shape.shape_id,
                        "reason":     mapping.notes or f"Manual review: {shape.shape_type}",
                        "risk_level": "high",
                        "effort_est": "4h–2d",
                        "process":    boomi_proc.name,
                    })

            # Pass 2: Build typed edges from connections
            for conn in boomi_proc.connections:
                from_node_id = shape_to_node.get(conn.from_shape_id)
                to_node_id   = shape_to_node.get(conn.to_shape_id)
                if not from_node_id or not to_node_id:
                    continue

                from_node = graph.nodes[from_node_id]
                edge_type, condition = self._classify_edge(
                    from_node, conn.branch_id, conn.label
                )
                edge = FlowEdge(
                    from_node=from_node_id,
                    to_node=to_node_id,
                    edge_type=edge_type,
                    label=conn.label or conn.branch_id,
                    condition_expr=condition,
                    branch_arm_index=int(conn.branch_id) if conn.branch_id and conn.branch_id.isdigit() else None,
                )
                graph.edges.append(edge)

            # Pass 3: Wire error_scope (try_catch → catch target)
            for shape in boomi_proc.shapes:
                if shape.raw_type == "catcherrors":
                    nid = shape_to_node.get(shape.shape_id)
                    if not nid:
                        continue
                    for edge in graph.edges:
                        if edge.from_node == nid and edge.edge_type == EdgeType.ERROR:
                            # Every node inside the try scope maps to this catch handler
                            for try_edge in graph.edges:
                                if try_edge.from_node == nid and try_edge.edge_type != EdgeType.ERROR:
                                    graph.error_scope[try_edge.to_node] = edge.to_node

            # ── Confidence scoring ───────────────────────────────────────────
            ai_shapes = sum(1 for n in graph.nodes.values() if n.requires_ai)
            man_shapes = sum(1 for n in graph.nodes.values() if n.manual_review)
            total = max(len(graph.nodes), 1)
            confidence = max(0.2,
                1.0 - (ai_shapes / total) * 0.4 - (man_shapes / total) * 0.5
            )

            # ── Build endpoints from connector nodes ─────────────────────────
            for node in graph.nodes.values():
                if node.node_type == NodeType.CONNECTOR and node.connector:
                    ep = self._connector_to_endpoint(node, seen_endpoints)
                    if ep:
                        ir_endpoints.append(ep)

            # ── v2.1: Extract field metadata from Boomi XML ─────────────────────
            import xml.etree.ElementTree as ET, re as _re
            boomi_root = None
            try:
                raw_src = Path(boomi_proc.source_file).read_text(errors='replace')
                raw_src = raw_src.replace('\r\n','\n').replace('\r','\n')
                raw_src = _re.sub(r'&#13;','',raw_src)
                raw_src = _re.sub(r'&#10;',' ',raw_src)
                boomi_root = ET.fromstring(raw_src)
            except Exception:
                pass

            field_meta = {}
            if boomi_root is not None:
                try:
                    field_meta = self._parser.extract_field_metadata(boomi_proc, boomi_root)
                except Exception as e:
                    logger.warning(f"[BOOMI IR v2.1] Field metadata extraction failed: {e}")

            # ── Enrich TransformConfig nodes with namespace + field data ─────────
            dominant_ns     = field_meta.get('source_namespace')
            dominant_prefix = field_meta.get('namespace_prefix')
            if dominant_ns and dominant_prefix:
                for node in graph.nodes.values():
                    if node.node_type == NodeType.TRANSFORM and node.transform:
                        if node.transform.groovy_code and (
                            dominant_ns in node.transform.groovy_code or
                            dominant_prefix in node.transform.groovy_code
                        ):
                            node.transform.source_namespace = dominant_ns
                            node.transform.namespace_prefix = dominant_prefix

            # Enrich Groovy transform nodes with extracted field names
            all_src_fields = field_meta.get('source_fields', [])
            all_tgt_fields = field_meta.get('target_fields', [])
            for node in graph.nodes.values():
                if node.node_type == NodeType.TRANSFORM and node.transform:
                    if node.transform.groovy_code:
                        # Assign fields seen in this specific script
                        code = node.transform.groovy_code
                        node.transform.input_fields  = [
                            f for f in all_src_fields if f in code
                        ]
                        node.transform.output_fields = [
                            f for f in all_tgt_fields if f in code
                        ]

            # Enrich ConnectorConfig nodes with operation_name and operation_type
            # Strategy: assign purpose based on HTTP method + sequence position + endpoint keys
            ep_keys    = field_meta.get('endpoint_keys', [])
            auth_keys  = [k for k in ep_keys if 'Auth' in k or 'auth' in k]
            data_keys  = [k for k in ep_keys if 'Auth' not in k and 'auth' not in k]

            # Collect connectors in graph walk order for positional heuristic
            connector_nodes = [
                n for n in graph.walk()
                if n.node_type == NodeType.CONNECTOR and n.connector
            ]
            # Positional assignment: first POST = AUTH, GET = source fetch,
            # last POST = CREATE/UPDATE based on operation_types
            has_update = 'UPDATE' in field_meta.get('operation_types', [])
            has_create = 'CREATE' in field_meta.get('operation_types', [])

            for idx_c, node in enumerate(connector_nodes):
                c = node.connector
                method = c.http_method
                protocol = c.protocol.lower()
                # SFTP connector → always SFTP_WRITE
                if protocol == 'sftp':
                    c.operation_type = 'SFTP_WRITE'
                    continue
                # HTTP connectors: classify by method + position
                if method == 'GET':
                    c.operation_type = 'GET_SOURCE'
                    c.operation_name = data_keys[0] if data_keys else None
                elif method == 'PUT':
                    c.operation_type = 'UPDATE'
                    c.operation_name = data_keys[0] if data_keys else None
                elif method == 'DELETE':
                    c.operation_type = 'DELETE'
                elif method == 'POST':
                    # Count how many POST http connectors we've seen before this one
                    http_posts_before = sum(
                        1 for prev in connector_nodes[:idx_c]
                        if prev.connector.http_method == 'POST'
                        and prev.connector.protocol.lower() != 'sftp'
                    )
                    if http_posts_before == 0:
                        # First HTTP POST = AUTH
                        c.operation_type = 'AUTH'
                        c.operation_name = auth_keys[0] if auth_keys else None
                    elif has_create and http_posts_before == 1:
                        c.operation_type = 'CREATE'
                        c.operation_name = data_keys[0] if data_keys else None
                    elif has_update and http_posts_before == 2:
                        c.operation_type = 'UPDATE'
                        c.operation_name = data_keys[0] if data_keys else None
                    else:
                        # Later POSTs = NOTIFY or secondary operations
                        c.operation_type = 'NOTIFY'
                        c.operation_name = auth_keys[0] if auth_keys else None

            # ── Assemble ProcessModel ────────────────────────────────────────────
            trigger_map = {
                "http": TriggerType.HTTP, "soap": TriggerType.HTTP,
                "queue": TriggerType.QUEUE, "file": TriggerType.FILE,
                "scheduler": TriggerType.SCHEDULER,
            }
            trigger = trigger_map.get(boomi_proc.trigger_type, TriggerType.SCHEDULER)

            ir_proc = ProcessModel(
                name=boomi_proc.name,
                trigger_type=trigger,
                trigger_config={
                    "boomi_trigger":    boomi_proc.trigger_type,
                    "cron_expression":  boomi_proc.cron_expression,
                    "has_doc_cache":    boomi_proc.has_doc_cache,
                    "has_pagination":   boomi_proc.has_pagination,
                },
                graph=graph,
                is_subflow=boomi_proc.is_subprocess,
                complexity_score=complexity_score,
                requires_ai=requires_ai,
                confidence=round(confidence, 3),
                source_file=boomi_proc.source_file,
                # v2.1 field metadata
                source_namespace  = field_meta.get('source_namespace'),
                namespace_prefix  = field_meta.get('namespace_prefix'),
                entity_name       = field_meta.get('entity_name'),
                source_fields     = field_meta.get('source_fields', []),
                target_fields     = field_meta.get('target_fields', []),
                field_mappings    = field_meta.get('field_mappings', []),
                operation_types   = field_meta.get('operation_types', []),
                endpoint_keys     = field_meta.get('endpoint_keys', []),
                sub_process_names = field_meta.get('sub_process_names', []),
                connector_purposes = field_meta.get('connector_purposes', {}),
            )
            ir_processes.append(ir_proc)
            confidence_per_process[ir_proc.process_id] = round(confidence, 3)

            if boomi_proc.trigger_type in ("http", "soap") and not boomi_proc.is_subprocess:
                svc = self._process_to_service(boomi_proc, ir_proc)
                ir_services.append(svc)
                ir_proc.service_id = svc.service_id

        logger.info(
            f"[BOOMI IR v2.1] {boomi_proc.name}: "
            f"{len(graph.nodes)} nodes, {len(graph.edges)} edges, "
            f"{len(graph.object_stores)} object stores, "
            f"entity={ir_proc.entity_name!r}, "
            f"ns={ir_proc.namespace_prefix!r}, "
            f"src_fields={len(ir_proc.source_fields)}, "
            f"confidence={confidence:.2f}"
        )

        unique_eps = list({ep.endpoint_id: ep for ep in ir_endpoints}.values())
        overall_confidence = (
            sum(confidence_per_process.values()) / len(confidence_per_process)
            if confidence_per_process else 1.0
        )

        all_shape_types = [s.shape_type for proc in processes for s in proc.shapes]
        required_connectors = self._registry.get_all_required_connectors(all_shape_types)

        ir = IntermediateRepresentation(
            provenance=Provenance(
                source_file_paths=[p.source_file for p in processes],
                source_technology="boomi",
                source_version="2024",
                migration_mode=MigrationMode.BROWNFIELD,
            ),
            solution=SolutionModel(
                name=solution_name,
                description=f"Migrated from Boomi: {project_name}",
                architecture_style=ArchitectureStyle.LIFT_SHIFT,
                target_runtime="mulesoft",
                source_technology="boomi",
                tags=[c["artifact"] for c in required_connectors],
            ),
            processes=ir_processes,
            transformations=ir_transforms,
            endpoints=unique_eps,
            services=ir_services,
            governance=GovernanceModel(manual_intervention_items=manual_items),
            generation_hints=GenerationHints(
                generate_api_spec=len(ir_services) > 0,
                generate_tests=True,
            ),
            confidence=ConfidenceModel(
                overall_score=round(overall_confidence, 3),
                per_process_scores=confidence_per_process,
                low_confidence_items=[pid for pid, sc in confidence_per_process.items() if sc < 0.6],
                requires_manual_review=[item["item_name"] for item in manual_items],
            ),
        )
        return ir

    # ── Graph builders ────────────────────────────────────────────────────────

    def _shape_to_node(
        self,
        shape: "BoomiShape",
        ir_transforms: list,
        process_id: str,
    ) -> StepNode:
        """Convert a BoomiShape into a typed StepNode."""
        mapping = self._registry.lookup(shape.shape_type)
        requires_ai   = mapping.requires_ai or bool(shape.groovy_code)
        manual_review = mapping.manual_flag
        confidence    = 0.5 if requires_ai else (0.3 if manual_review else 0.95)

        node = StepNode(
            node_type=self._shape_type_to_node_type(shape.shape_type),
            source_shape_id=shape.shape_id,
            label=shape.name or shape.shape_type,
            requires_ai=requires_ai,
            manual_review=manual_review,
            confidence=confidence,
        )

        # ── Type-specific config ─────────────────────────────────────────────

        if node.node_type == NodeType.CONNECTOR:
            method = shape.config.get("http_method", "POST")
            node.connector = ConnectorConfig(
                protocol=shape.config.get("connector_type", "http"),
                http_method=method,
                retry_count=3,
                raw_boomi_conn_id=shape.config.get("connection_id"),
            )

        elif node.node_type == NodeType.TRANSFORM:
            if shape.groovy_code:
                xf = TransformationModel(
                    process_id=process_id,
                    node_id=node.node_id,
                    name=shape.name or shape.shape_id,
                    transform_type=TransformType.GROOVY,
                    raw_source=shape.groovy_code,
                    logic_summary=shape.config.get("script_summary"),
                    requires_ai=True,
                    confidence=0.4,
                )
                ir_transforms.append(xf)
                node.transform = TransformConfig(
                    transform_type=TransformType.GROOVY,
                    groovy_code=shape.groovy_code,
                    groovy_summary=shape.config.get("script_summary"),
                    requires_ai=True,
                )
            else:
                node.transform = TransformConfig(
                    transform_type=TransformType.MAPPING,
                    map_id=shape.config.get("map_id"),
                    field_count=len(shape.map_fields),
                    requires_ai=len(shape.map_fields) > 15,
                )

        elif node.node_type == NodeType.DECISION:
            node.decision = DecisionConfig(
                comparison=shape.config.get("comparison", "equals"),
                left_expr=shape.config.get("decision_left"),
                right_cache_id=shape.config.get("decision_right_cache"),
            )

        elif node.node_type == NodeType.BRANCH:
            node.branch = BranchConfig(arm_count=shape.branch_arms or 2)

        elif node.node_type == NodeType.FOREACH:
            node.foreach = ForEachConfig(
                batch_size=shape.config.get("for_each_count", 1),
                parallel=shape.config.get("chunk_style", "threadOnly") != "threadOnly",
            )

        elif node.node_type == NodeType.TRY_CATCH:
            node.try_catch = TryCatchConfig(
                catch_all=shape.config.get("catch_all", True),
                retry_count=shape.config.get("retry_count", 0),
            )

        elif node.node_type in (NodeType.CACHE_OP,):
            op_map = {
                "cache_load":     CacheOperation.LOAD,
                "cache_retrieve": CacheOperation.RETRIEVE,
                "cache_remove":   CacheOperation.REMOVE,
            }
            node.cache_op = CacheConfig(
                cache_id=shape.cache_id or "unknown",
                operation=op_map.get(shape.shape_type, CacheOperation.LOAD),
                os_name=f"os_{(shape.cache_id or 'cache')[:8]}",
            )

        elif node.node_type == NodeType.SET_VARIABLE:
            variables = []
            for dp in shape.doc_properties:
                var_name = dp.get("name", "").replace("Dynamic Process Property - ", "").replace("Dynamic Document Property - ", "")
                sources  = dp.get("sources", [])
                val = ""
                for src in sources:
                    if src.get("type") == "process":
                        val = f"#[vars.{src.get('value', '')}]"
                    elif src.get("type") == "static":
                        val = src.get("static_value", "")
                    elif src.get("type") == "profile":
                        val = f"#[payload.{src.get('value', '')}]"
                if var_name:
                    variables.append({"name": var_name, "value": val, "scope": "INVOCATION"})
            node.set_variable = SetVariableConfig(variables=variables)

        elif node.node_type == NodeType.FLOW_REF:
            node.flow_ref = FlowRefConfig(
                target_process_name=shape.name or shape.config.get("process_id", ""),
                target_process_id=shape.config.get("process_id"),
                is_external=not bool(shape.config.get("process_id")),
            )

        elif node.node_type == NodeType.STOP:
            # Determine exit context from predecessors (best-effort)
            node.exit_context = ExitContext.UNKNOWN

        return node

    def _classify_edge(
        self,
        from_node: StepNode,
        branch_id: Optional[str],
        label: Optional[str],
    ) -> tuple:
        """Return (EdgeType, condition_expr) for an edge leaving from_node."""
        if from_node.node_type == NodeType.TRY_CATCH:
            if branch_id == "error" or label == "Catch":
                return EdgeType.ERROR, None
            return EdgeType.NORMAL, None

        if from_node.node_type == NodeType.DECISION:
            if branch_id == "true" or label == "True":
                return EdgeType.TRUE, None
            if branch_id == "false" or label == "False":
                return EdgeType.FALSE, None
            return EdgeType.DEFAULT, None

        if from_node.node_type == NodeType.BRANCH:
            return EdgeType.BRANCH_ARM, None

        if from_node.node_type == NodeType.FLOW_REF:
            if branch_id == "default" or branch_id is None:
                return EdgeType.NORMAL, None

        return EdgeType.NORMAL, None

    def _shape_type_to_node_type(self, shape_type: str) -> NodeType:
        return {
            "start":        NodeType.START,
            "stop":         NodeType.STOP,
            "connector":    NodeType.CONNECTOR,
            "dataprocess":  NodeType.TRANSFORM,
            "map":          NodeType.TRANSFORM,
            "transform":    NodeType.TRANSFORM,
            "decision":     NodeType.DECISION,
            "branch":       NodeType.BRANCH,
            "foreach":      NodeType.FOREACH,
            "try_catch":    NodeType.TRY_CATCH,
            "cache_load":   NodeType.CACHE_OP,
            "cache_retrieve": NodeType.CACHE_OP,
            "cache_remove": NodeType.CACHE_OP,
            "set_variable": NodeType.SET_VARIABLE,
            "flow_ref":     NodeType.FLOW_REF,
            "logger":       NodeType.LOGGER,
            "reply":        NodeType.STOP,
        }.get(shape_type, NodeType.UNKNOWN)

    def _connector_to_endpoint(
        self, node: StepNode, seen: Dict[str, str]
    ) -> Optional["EndpointModel"]:
        cfg = node.connector
        if not cfg:
            return None
        proto_map = {"http": Protocol.HTTP, "https": Protocol.HTTPS, "jdbc": Protocol.JDBC,
                     "jms": Protocol.JMS, "sftp": Protocol.SFTP, "ftp": Protocol.FTP,
                     "soap": Protocol.SOAP, "kafka": Protocol.KAFKA}
        protocol = proto_map.get(cfg.protocol, Protocol.HTTP)
        key = f"{cfg.protocol}:{cfg.raw_boomi_conn_id or node.node_id}"
        if key in seen:
            return None
        seen[key] = node.node_id
        return EndpointModel(
            name=node.label or f"endpoint-{node.node_id[:6]}",
            protocol=protocol,
            connection_details={"boomi_conn_id": cfg.raw_boomi_conn_id},
        )

    def _process_to_service(self, boomi_proc: "BoomiProcess", ir_proc: "ProcessModel") -> "ServiceModel":
        return ServiceModel(
            name=boomi_proc.name,
            tier=ServiceTier.PROCESS,
            protocol=Protocol.HTTP,
            path=f"/api/v1/{boomi_proc.name.lower().replace(' ', '-')}",
            http_method="POST",
            description=f"Migrated from Boomi process: {boomi_proc.name}",
        )

