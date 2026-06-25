"""
Dell Boomi → Mule 4 — Canonical Intermediate Representation (IR) Schema  v2.1
======================================================================
IR is the universal contract: source parsers write it, target generators read it.
No source or target technology is referenced here.

v2.1 additions (field metadata extraction)
───────────────────────────────────────────
Added first-class field-name and namespace metadata to the IR so generators
never need to hardcode process-specific field names.

New fields on ConnectorConfig:
  - operation_name    : str  — cross-reference key (e.g. "GetApexSummitAICostCenter")
  - operation_type    : str  — "UPDATE" | "CREATE" | "GET" | "AUTH" etc.

New fields on TransformConfig:
  - source_namespace  : Optional[str]  — XML namespace URI (e.g. "urn:com.workday.report/SummitAI_Cost_Center")
  - namespace_prefix  : Optional[str]  — e.g. "wd"
  - input_fields      : List[str]      — field names read by this transform
  - output_fields     : List[str]      — field names written by this transform

New model: FieldMapping
  - source fields → target fields with transformation notes

New fields on ProcessModel:
  - source_namespace  : Optional[str]  — dominant source namespace if any
  - entity_name       : Optional[str]  — e.g. "CostCenter", "User", "Location"
  - field_mappings    : List[FieldMapping]
  - operation_types   : List[str]      — ["UPDATE","CREATE"] etc.
  - sub_process_names : List[str]      — external sub-process references by name

v2 redesign — Graph-aware IR
─────────────────────────────
v1 represented processes as a flat List[StepModel] ordered by sequence integer.
This lost every structural concept that makes integration logic work.
v2 replaces the flat list with a directed graph (ProcessGraph).
"""

from __future__ import annotations
from enum import Enum
from typing import Any, Dict, List, Optional, Union
try:
    from pydantic import BaseModel, Field
except ImportError:
    from boomi_mule_converter.ir._pydantic_compat import BaseModel, Field
import uuid
from datetime import datetime


# ── Enumerations ───────────────────────────────────────────────────────────────

class ArchitectureStyle(str, Enum):
    API_LED      = "api_led"
    EVENT_DRIVEN = "event_driven"
    BATCH        = "batch"
    SOA          = "soa"
    HYBRID       = "hybrid"
    LIFT_SHIFT   = "lift_shift"

class ServiceTier(str, Enum):
    EXPERIENCE = "experience"
    PROCESS    = "process"
    SYSTEM     = "system"
    UTILITY    = "utility"

class Protocol(str, Enum):
    HTTP    = "http"
    HTTPS   = "https"
    AMQP    = "amqp"
    MQTT    = "mqtt"
    JDBC    = "jdbc"
    FTP     = "ftp"
    SFTP    = "sftp"
    SOAP    = "soap"
    KAFKA   = "kafka"
    JMS     = "jms"
    FILE    = "file"
    TIMER   = "timer"

class TransformType(str, Enum):
    XSLT      = "xslt"
    ESQL      = "esql"
    DATAWEAVE = "dataweave"
    JAVA      = "java"
    GROOVY    = "groovy"
    RULE      = "rule"
    MAPPING   = "mapping"
    CUSTOM    = "custom"

class TriggerType(str, Enum):
    HTTP      = "http"
    QUEUE     = "queue"
    SCHEDULER = "scheduler"
    FILE      = "file"
    EVENT     = "event"
    SOAP      = "soap"

class MigrationMode(str, Enum):
    BROWNFIELD = "brownfield"
    GREENFIELD = "greenfield"
    HYBRID     = "hybrid"

class Phase(str, Enum):
    ANALYSIS = "analysis"
    DESIGN   = "design"
    MAPPING  = "mapping"
    CONTRACT = "contract"
    DEVELOP  = "develop"
    TEST     = "test"
    DEPLOY   = "deploy"

class EdgeType(str, Enum):
    NORMAL      = "normal"
    TRUE        = "true"
    FALSE       = "false"
    ERROR       = "error"
    BRANCH_ARM  = "branch_arm"
    LOOP_BACK   = "loop_back"
    DEFAULT     = "default"

class NodeType(str, Enum):
    START        = "start"
    STOP         = "stop"
    CONNECTOR    = "connector"
    TRANSFORM    = "transform"
    DECISION     = "decision"
    BRANCH       = "branch"
    FOREACH      = "foreach"
    TRY_CATCH    = "try_catch"
    CACHE_OP     = "cache_op"
    SET_VARIABLE = "set_variable"
    FLOW_REF     = "flow_ref"
    LOGGER       = "logger"
    UNKNOWN      = "unknown"

class CacheOperation(str, Enum):
    LOAD     = "load"
    STORE    = "store"
    REMOVE   = "remove"
    RETRIEVE = "retrieve"

class ExitContext(str, Enum):
    SUCCESS = "success"
    ERROR   = "error"
    SKIP    = "skip"
    UNKNOWN = "unknown"


# ── v2.1: Field mapping model ─────────────────────────────────────────────────

class FieldMapping(BaseModel):
    """
    Maps a source field to a target field.
    Extracted from Boomi Map components, Groovy scripts, and doc properties.
    Used by generators to produce correct DataWeave without hardcoding.
    """
    source_field:   str                      # e.g. "CostCenterPrimaryOwnerNm"
    target_field:   str                      # e.g. "d_manager"
    source_path:    Optional[str] = None     # XPath or DW expression
    target_path:    Optional[str] = None
    transform_note: Optional[str] = None     # e.g. "join multiple values with comma"
    data_type:      Optional[str] = None     # e.g. "string", "datetime"
    format_hint:    Optional[str] = None     # e.g. "yyyy-MM-dd HH:mm:ss.SSS"


# ── v2: Typed node config payloads ────────────────────────────────────────────

class ConnectorConfig(BaseModel):
    """HTTP/DB/JMS/SFTP connector call. v2.1 adds operation metadata."""
    protocol:           str = "http"
    http_method:        str = "POST"
    path_property:      Optional[str] = None
    host_property:      Optional[str] = None
    port_property:      Optional[str] = None
    auth_ref:           Optional[str] = None
    retry_count:        int = 3
    timeout_ms:         int = 30000
    response_timeout_ms: int = 300000
    raw_boomi_conn_id:  Optional[str] = None
    # v2.1 additions
    operation_name:     Optional[str] = None   # cross-ref key e.g. "GetApexSummitAICostCenter"
    operation_type:     Optional[str] = None   # "GET"|"POST"|"PUT"|"AUTH"|"UPDATE"|"CREATE"

class TransformConfig(BaseModel):
    """DataWeave / Groovy / XSLT transformation. v2.1 adds field metadata."""
    transform_type:  TransformType = TransformType.MAPPING
    source_format:   str = "application/xml"
    target_format:   str = "application/json"
    groovy_code:     Optional[str] = None
    groovy_summary:  Optional[str] = None
    dw_script:       Optional[str] = None
    field_count:     int = 0
    requires_ai:     bool = False
    map_id:          Optional[str] = None
    # v2.1 additions — extracted from Groovy/Map analysis
    source_namespace:  Optional[str] = None   # e.g. "urn:com.workday.report/SummitAI_Cost_Center"
    namespace_prefix:  Optional[str] = None   # e.g. "wd"
    input_fields:      List[str] = Field(default_factory=list)   # source field names
    output_fields:     List[str] = Field(default_factory=list)   # target field names
    field_mappings:    List[FieldMapping] = Field(default_factory=list)

class DecisionConfig(BaseModel):
    comparison:     str = "equals"
    left_expr:      Optional[str] = None
    right_expr:     Optional[str] = None
    right_cache_id: Optional[str] = None
    generated_dw_condition: Optional[str] = None

class BranchConfig(BaseModel):
    arm_count:       int = 2
    join_strategy:   str = "scatter_gather"

class ForEachConfig(BaseModel):
    collection_expr: Optional[str] = None
    batch_size:      int = 1
    parallel:        bool = False
    timeout_ms:      Optional[int] = None

class TryCatchConfig(BaseModel):
    catch_all:       bool = True
    retry_count:     int = 0
    error_types:     List[str] = Field(default_factory=list)

class CacheConfig(BaseModel):
    cache_id:        str
    operation:       CacheOperation = CacheOperation.LOAD
    os_name:         Optional[str] = None
    key_expr:        Optional[str] = None
    value_expr:      Optional[str] = None

class SetVariableConfig(BaseModel):
    variables: List[Dict[str, str]] = Field(default_factory=list)

class FlowRefConfig(BaseModel):
    target_process_id:   Optional[str] = None
    target_process_name: str = ""
    is_external:         bool = False


# ── v2: Graph nodes and edges ─────────────────────────────────────────────────

class FlowEdge(BaseModel):
    edge_id:        str = Field(default_factory=lambda: f"e-{uuid.uuid4().hex[:6]}")
    from_node:      str
    to_node:        str
    edge_type:      EdgeType = EdgeType.NORMAL
    label:          Optional[str] = None
    condition_expr: Optional[str] = None
    branch_arm_index: Optional[int] = None


class StepNode(BaseModel):
    node_id:        str = Field(default_factory=lambda: f"n-{uuid.uuid4().hex[:8]}")
    node_type:      NodeType = NodeType.UNKNOWN
    source_shape_id: Optional[str] = None
    label:          Optional[str] = None
    requires_ai:    bool = False
    manual_review:  bool = False
    confidence:     float = 1.0

    connector:    Optional[ConnectorConfig]   = None
    transform:    Optional[TransformConfig]   = None
    decision:     Optional[DecisionConfig]    = None
    branch:       Optional[BranchConfig]      = None
    foreach:      Optional[ForEachConfig]     = None
    try_catch:    Optional[TryCatchConfig]    = None
    cache_op:     Optional[CacheConfig]       = None
    set_variable: Optional[SetVariableConfig] = None
    flow_ref:     Optional[FlowRefConfig]     = None

    exit_context: Optional[ExitContext] = None
    raw_properties: Dict[str, Any] = Field(default_factory=dict)


class ProcessGraph(BaseModel):
    nodes:       Dict[str, StepNode] = Field(default_factory=dict)
    edges:       List[FlowEdge]      = Field(default_factory=list)
    entry_node:  Optional[str]       = None
    exit_nodes:  List[str]           = Field(default_factory=list)
    error_scope: Dict[str, str]      = Field(default_factory=dict)
    object_stores:   List[CacheConfig]      = Field(default_factory=list)
    sub_flow_refs:   List[FlowRefConfig]    = Field(default_factory=list)

    def successors(self, node_id: str) -> List[tuple]:
        return [(e, self.nodes[e.to_node]) for e in self.edges
                if e.from_node == node_id and e.to_node in self.nodes]

    def predecessors(self, node_id: str) -> List[tuple]:
        return [(e, self.nodes[e.from_node]) for e in self.edges
                if e.to_node == node_id and e.from_node in self.nodes]

    def walk(self, start_node_id: Optional[str] = None) -> List[StepNode]:
        start = start_node_id or self.entry_node
        if not start:
            return list(self.nodes.values())
        visited, queue, result = set(), [start], []
        while queue:
            nid = queue.pop(0)
            if nid in visited:
                continue
            visited.add(nid)
            node = self.nodes.get(nid)
            if node:
                result.append(node)
                queue.extend(e.to_node for e in self.edges
                             if e.from_node == nid and e.to_node not in visited)
        return result

    def decision_branches(self, node_id: str) -> Dict[str, Optional[StepNode]]:
        branches = {}
        for edge in self.edges:
            if edge.from_node == node_id:
                key = edge.edge_type.value if edge.edge_type != EdgeType.NORMAL else (edge.label or "default")
                branches[key] = self.nodes.get(edge.to_node)
        return branches

    def try_catch_paths(self, node_id: str) -> Dict[str, Optional[StepNode]]:
        paths = {}
        for edge in self.edges:
            if edge.from_node == node_id:
                if edge.edge_type == EdgeType.ERROR:
                    paths["catch"] = self.nodes.get(edge.to_node)
                else:
                    paths["try"] = self.nodes.get(edge.to_node)
        return paths

    def branch_arms(self, node_id: str) -> List[tuple]:
        arms = [(e.branch_arm_index or 0, e, self.nodes.get(e.to_node))
                for e in self.edges
                if e.from_node == node_id and e.edge_type == EdgeType.BRANCH_ARM]
        return sorted(arms, key=lambda x: x[0])


# ── Unchanged sub-models ───────────────────────────────────────────────────────

class Provenance(BaseModel):
    source_file_paths:  List[str] = Field(default_factory=list)
    parser_version:     str = "2.1"
    parse_timestamp:    str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    ir_author:          str = "dell-boomi-mule-converter"
    source_technology:  Optional[str] = None
    source_version:     Optional[str] = None
    enrichment_history: List[Dict[str, Any]] = Field(default_factory=list)
    migration_mode:     MigrationMode = MigrationMode.BROWNFIELD


class SolutionModel(BaseModel):
    solution_id:       str = Field(default_factory=lambda: f"sol-{uuid.uuid4().hex[:8]}")
    name:              str
    version:           str = "1.0.0"
    domain:            Optional[str] = None
    description:       Optional[str] = None
    architecture_style: ArchitectureStyle = ArchitectureStyle.LIFT_SHIFT
    target_runtime:    str = "mulesoft"
    source_technology: Optional[str] = None
    source_version:    Optional[str] = None
    tags:              List[str] = Field(default_factory=list)


class EndpointModel(BaseModel):
    endpoint_id:        str = Field(default_factory=lambda: f"ep-{uuid.uuid4().hex[:8]}")
    name:               str
    protocol:           Protocol
    host_property:      Optional[str] = None
    port_property:      Optional[str] = None
    path:               Optional[str] = None
    credentials_ref:    Optional[str] = None
    ssl_enabled:        bool = False
    timeout_ms:         Optional[int] = None
    used_by_services:   List[str] = Field(default_factory=list)
    connection_details: Dict[str, Any] = Field(default_factory=dict)


class TransformationModel(BaseModel):
    transform_id:        str = Field(default_factory=lambda: f"xf-{uuid.uuid4().hex[:8]}")
    process_id:          Optional[str] = None
    node_id:             Optional[str] = None
    name:                str
    transform_type:      TransformType
    source_format:       Optional[str] = None
    target_format:       Optional[str] = None
    logic_summary:       Optional[str] = None
    raw_source:          Optional[str] = None
    ai_generated_target: Optional[str] = None
    requires_ai:         bool = False
    confidence:          float = 1.0


class ErrorHandlerModel(BaseModel):
    handler_id:     str = Field(default_factory=lambda: f"eh-{uuid.uuid4().hex[:8]}")
    exception_type: str = "*"
    strategy:       str = "propagate"
    max_retries:    int = 0
    retry_delay_ms: int = 1000
    dlq_endpoint:   Optional[str] = None


# ── v1 StepModel — DEPRECATED ─────────────────────────────────────────────────

class StepModel(BaseModel):
    step_id:      str = Field(default_factory=lambda: f"s-{uuid.uuid4().hex[:8]}")
    sequence:     int = 0
    step_type:    str
    description:  Optional[str] = None
    transform_id: Optional[str] = None
    endpoint_id:  Optional[str] = None
    condition:    Optional[str] = None
    properties:   Dict[str, Any] = Field(default_factory=dict)


# ── ProcessModel — v2.1: adds entity-level metadata ──────────────────────────

class ProcessModel(BaseModel):
    process_id:      str = Field(default_factory=lambda: f"proc-{uuid.uuid4().hex[:8]}")
    service_id:      Optional[str] = None
    name:            str
    trigger_type:    TriggerType = TriggerType.HTTP
    trigger_config:  Dict[str, Any] = Field(default_factory=dict)

    graph:           ProcessGraph = Field(default_factory=ProcessGraph)
    steps:           List[StepModel] = Field(default_factory=list)   # v1 compat

    subflows:        List[str] = Field(default_factory=list)
    error_handlers:  List[ErrorHandlerModel] = Field(default_factory=list)
    is_subflow:      bool = False
    is_test:         bool = False
    transaction_type: Optional[str] = None
    complexity_score: int = 1
    requires_ai:     bool = False
    confidence:      float = 1.0
    source_file:     Optional[str] = None

    # v2.1: entity-level metadata extracted from Boomi XML
    source_namespace:   Optional[str] = None   # dominant XML namespace URI
    namespace_prefix:   Optional[str] = None   # namespace prefix (e.g. "wd")
    entity_name:        Optional[str] = None   # e.g. "CostCenter", "User"
    source_fields:      List[str] = Field(default_factory=list)   # all source field names
    target_fields:      List[str] = Field(default_factory=list)   # all target field names
    field_mappings:     List[FieldMapping] = Field(default_factory=list)
    operation_types:    List[str] = Field(default_factory=list)   # ["UPDATE","CREATE"]
    sub_process_names:  List[str] = Field(default_factory=list)   # external sub-process names
    endpoint_keys:      List[str] = Field(default_factory=list)   # API endpoint key names
    connector_purposes: Dict[str, str] = Field(default_factory=dict)  # shape_id → purpose


class ServiceModel(BaseModel):
    service_id:         str = Field(default_factory=lambda: f"svc-{uuid.uuid4().hex[:8]}")
    name:               str
    tier:               ServiceTier = ServiceTier.PROCESS
    protocol:           Protocol = Protocol.HTTP
    path:               Optional[str] = None
    http_method:        Optional[str] = None
    description:        Optional[str] = None
    request_schema:     Optional[Dict[str, Any]] = None
    response_schema:    Optional[Dict[str, Any]] = None
    consumers:          List[str] = Field(default_factory=list)
    producers:          List[str] = Field(default_factory=list)
    sla_ms:             Optional[int] = None
    suggested_mule_app: Optional[str] = None
    raml_resource:      Optional[str] = None


class DeploymentModel(BaseModel):
    target_runtime:      str = "mulesoft"
    runtime_version:     str = "4.9.10"
    packaging_type:      str = "jar"
    artifact_id:         Optional[str] = None
    group_id:            Optional[str] = "com.example"
    env_tiers:           List[str] = Field(default_factory=lambda: ["dev", "qa", "prod"])
    properties_files:    List[str] = Field(default_factory=list)
    deployment_platform: str = "cloudhub"
    cicd_hints:          Dict[str, Any] = Field(default_factory=dict)


class TestingModel(BaseModel):
    test_strategy:         str = "unit+integration"
    unit_test_ids:         List[str] = Field(default_factory=list)
    integration_test_ids:  List[str] = Field(default_factory=list)
    sample_payloads:       List[Dict[str, Any]] = Field(default_factory=list)
    regression_baselines:  List[str] = Field(default_factory=list)


class GovernanceModel(BaseModel):
    phase:                     Phase = Phase.ANALYSIS
    migration_id:              str = Field(default_factory=lambda: f"mig-{uuid.uuid4().hex[:8]}")
    review_status:             str = "pending"
    owner:                     Optional[str] = None
    manual_intervention_items: List[Dict[str, Any]] = Field(default_factory=list)
    traceability_matrix:       List[Dict[str, str]] = Field(default_factory=list)


class ConfidenceModel(BaseModel):
    overall_score:          float = 1.0
    per_process_scores:     Dict[str, float] = Field(default_factory=dict)
    per_transform_scores:   Dict[str, float] = Field(default_factory=dict)
    low_confidence_items:   List[str] = Field(default_factory=list)
    requires_manual_review: List[str] = Field(default_factory=list)


class GenerationHints(BaseModel):
    architecture_style_override: Optional[ArchitectureStyle] = None
    target_framework_pack:       str = "mulesoft-default"
    logging_framework:           str = "log4j2"
    error_framework:             str = "global-error-handler"
    observability_pack:          str = "splunk"
    naming_convention:           str = "kebab-case"
    split_by_tier:               bool = False
    merge_flows:                 bool = False
    generate_api_spec:           bool = True
    generate_tests:              bool = True


# ── Root IR ────────────────────────────────────────────────────────────────────

class IntermediateRepresentation(BaseModel):
    """
    Dell Boomi → Mule 4 Canonical IR v2.1 — graph-aware + field-metadata-aware, platform-neutral.
    Source parsers write it. Target generators read it.
    Nothing bypasses it.
    """
    ir_version:      str = "2.1"
    ir_id:           str = Field(default_factory=lambda: str(uuid.uuid4()))

    provenance:      Provenance
    solution:        SolutionModel
    services:        List[ServiceModel]        = Field(default_factory=list)
    processes:       List[ProcessModel]        = Field(default_factory=list)
    transformations: List[TransformationModel] = Field(default_factory=list)
    endpoints:       List[EndpointModel]       = Field(default_factory=list)
    deployment:      DeploymentModel           = Field(default_factory=DeploymentModel)
    testing:         TestingModel              = Field(default_factory=TestingModel)
    governance:      GovernanceModel           = Field(default_factory=GovernanceModel)
    generation_hints: GenerationHints          = Field(default_factory=GenerationHints)
    confidence:      ConfidenceModel           = Field(default_factory=ConfidenceModel)

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()

    def get_process(self, process_id: str) -> Optional[ProcessModel]:
        return next((p for p in self.processes if p.process_id == process_id), None)

    def get_service(self, service_id: str) -> Optional[ServiceModel]:
        return next((s for s in self.services if s.service_id == service_id), None)

    def get_transform(self, transform_id: str) -> Optional[TransformationModel]:
        return next((t for t in self.transformations if t.transform_id == transform_id), None)

    def get_low_confidence_processes(self, threshold: float = 0.7) -> List[ProcessModel]:
        return [p for p in self.processes if p.confidence < threshold]

    def get_ai_required_processes(self) -> List[ProcessModel]:
        return [p for p in self.processes if p.requires_ai]

    def compute_overall_confidence(self) -> float:
        scores = [p.confidence for p in self.processes] + \
                 [t.confidence for t in self.transformations]
        return round(sum(scores) / len(scores), 3) if scores else 1.0
