"""
process_classifier.py
=====================
Classifies a Boomi ProcessModel into a recognised integration pattern and
returns the exact set of flows that should be generated for that pattern.

Design principle: every decision is driven by the IR — no hardcoded process
names, no assumptions about which Boomi file was input.

Recognised patterns
-------------------
SCHEDULER_SYNC       Scheduled batch sync: fetch source XML → compare with
                     target system → upsert (UPDATE + CREATE). Has auth token
                     caching, foreach, pagination optional.
                     Example: ApexSummitAICostCenter (Workday → Summit Apex)

SCHEDULER_EXTRACT    Scheduled one-way extract: fetch source → push to target.
                     No comparison, no lookup map, no UPDATE path.

SCHEDULER_NOTIFY     Scheduled notification/report: fetch data → format →
                     send email/SFTP. No upsert at all.

HTTP_SYNC            HTTP listener → validate → call downstream system →
                     respond. Synchronous request/reply.

HTTP_TRANSFORM       HTTP listener → transform payload → respond. No external
                     callout (or single callout). Simplest pattern.

UNKNOWN              None of the above matched. Falls back to minimal scaffold.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Dict, Any

from boomi_mule_converter.ir.schema import NodeType, TriggerType


class ProcessPattern(str, Enum):
    SCHEDULER_SYNC      = "SCHEDULER_SYNC"
    SCHEDULER_EXTRACT   = "SCHEDULER_EXTRACT"
    SCHEDULER_NOTIFY    = "SCHEDULER_NOTIFY"
    HTTP_SYNC           = "HTTP_SYNC"
    HTTP_TRANSFORM      = "HTTP_TRANSFORM"
    UNKNOWN             = "UNKNOWN"


@dataclass
class ClassificationResult:
    pattern:          ProcessPattern
    confidence:       float          # 0.0–1.0
    reasons:          List[str]      # why this pattern was chosen
    flows_to_generate: List[str]     # logical flow names to write
    config_sections:  List[str]      # which YAML config sections to include
    http_configs:     List[str]      # which HTTP request-configs to add to globalConfig
    has_auth:         bool = False
    has_pagination:   bool = False
    has_foreach:      bool = False
    has_error_dump:   bool = False   # SFTP/email error reporting
    has_sub_flow:     bool = False
    entity_name:      str  = ""
    operation_types:  List[str] = field(default_factory=list)


def classify(ir_proc) -> ClassificationResult:
    """
    Classify a ProcessModel into a ProcessPattern using IR signals only.
    Returns a ClassificationResult with the exact flow list to generate.
    """
    graph = ir_proc.graph
    trigger = ir_proc.trigger_type
    ops = ir_proc.operation_types or []
    purposes = ir_proc.connector_purposes or {}
    entity = ir_proc.entity_name or ""

    # ── Collect IR signals ────────────────────────────────────────────────────
    is_scheduler = (trigger == TriggerType.SCHEDULER or
                    "scheduler" in str(trigger).lower())
    is_http      = (trigger == TriggerType.HTTP or
                    "http" in str(trigger).lower())

    # Node type flags
    node_types = {n.node_type for n in graph.nodes.values()}
    has_foreach    = NodeType.FOREACH    in node_types
    has_cache      = NodeType.CACHE_OP   in node_types
    has_try_catch  = NodeType.TRY_CATCH  in node_types
    has_flow_ref   = NodeType.FLOW_REF   in node_types
    has_branch     = NodeType.BRANCH     in node_types

    connector_nodes = [n for n in graph.nodes.values()
                       if n.node_type == NodeType.CONNECTOR and n.connector]

    # Connector purpose flags
    purpose_set = set(purposes.values())
    # has_auth = true only when there is BOTH a token cache AND an AUTH connector
    # (not just any cache node — WorkOrders has caches that are not auth tokens)
    has_auth       = ("AUTH" in purpose_set and has_cache) or ("AUTH" in purpose_set)
    has_get_source = "GET_SOURCE" in purpose_set
    has_update     = "UPDATE"     in purpose_set or "UPDATE" in ops
    has_create     = "CREATE"     in purpose_set or "CREATE" in ops
    has_sftp       = "SFTP_WRITE" in purpose_set
    has_notify     = "NOTIFY"     in purpose_set
    has_sub_flow   = len(graph.sub_flow_refs) > 0
    has_pagination = ir_proc.trigger_config.get("has_pagination", False)

    # Count HTTP connectors by method
    get_count  = sum(1 for n in connector_nodes
                     if (n.connector.http_method or "").upper() == "GET")
    post_count = sum(1 for n in connector_nodes
                     if (n.connector.http_method or "").upper() == "POST")
    put_count  = sum(1 for n in connector_nodes
                     if (n.connector.http_method or "").upper() == "PUT")

    has_error_dump = has_sftp or has_notify

    # ── Pattern matching ──────────────────────────────────────────────────────
    reasons = []

    if is_scheduler and has_foreach and has_get_source and (has_update or has_create) and has_auth:
        pattern    = ProcessPattern.SCHEDULER_SYNC
        confidence = 0.95
        reasons = [
            f"Scheduler trigger",
            f"foreach loop ({has_foreach})",
            f"GET_SOURCE connector",
            f"operation_types={ops}",
            f"token caching (CACHE_OP nodes)",
        ]
        flows = _scheduler_sync_flows(
            has_auth, has_pagination, has_sftp, has_sub_flow,
            has_update, has_create, entity
        )
        configs  = _scheduler_sync_configs(has_sftp, has_auth)
        http_cfgs = _scheduler_sync_http_configs(has_sftp)

    elif is_scheduler and has_get_source and not has_foreach and not has_update:
        pattern    = ProcessPattern.SCHEDULER_EXTRACT
        confidence = 0.85
        reasons = [
            "Scheduler trigger",
            "GET_SOURCE connector",
            "No foreach → single-pass extract",
            "No UPDATE → one-way push",
        ]
        flows    = _scheduler_extract_flows(has_auth, has_error_dump)
        configs  = ["source", "target", "error"]
        http_cfgs = ["HTTP_Request_configuration", "HTTP_Request_configuration_target"]

    elif is_scheduler and (has_sftp or has_notify) and not has_get_source:
        pattern    = ProcessPattern.SCHEDULER_NOTIFY
        confidence = 0.80
        reasons = [
            "Scheduler trigger",
            "No source GET → internal data",
            "SFTP or notify connector → outbound notification",
        ]
        flows    = _scheduler_notify_flows(has_sftp)
        configs  = ["notification"]
        http_cfgs = ["HTTP_Request_configuration_email"]

    elif is_http and (has_update or has_create or get_count >= 1):
        pattern    = ProcessPattern.HTTP_SYNC
        confidence = 0.90
        reasons = [
            "HTTP listener trigger",
            f"Downstream connectors: GET={get_count} POST={post_count} PUT={put_count}",
            f"operation_types={ops}",
        ]
        flows    = _http_sync_flows(has_auth, has_error_dump)
        configs  = ["api", "downstream", "error"]
        http_cfgs = ["HTTP_Request_configuration_downstream"]

    elif is_http:
        pattern    = ProcessPattern.HTTP_TRANSFORM
        confidence = 0.85
        reasons = [
            "HTTP listener trigger",
            "No complex downstream connectors → transform-only",
        ]
        flows    = _http_transform_flows()
        configs  = ["api"]
        http_cfgs = []

    else:
        pattern    = ProcessPattern.UNKNOWN
        confidence = 0.40
        reasons    = [f"trigger={trigger}, ops={ops}, connectors={len(connector_nodes)}"]
        flows    = _unknown_scaffold_flows()
        configs  = ["base"]
        http_cfgs = []

    return ClassificationResult(
        pattern=pattern,
        confidence=confidence,
        reasons=reasons,
        flows_to_generate=flows,
        config_sections=configs,
        http_configs=http_cfgs,
        has_auth=has_auth,
        has_pagination=has_pagination,
        has_foreach=has_foreach,
        has_error_dump=has_error_dump,
        has_sub_flow=has_sub_flow,
        entity_name=entity,
        operation_types=ops,
    )


# ── Flow lists per pattern ────────────────────────────────────────────────────

def _scheduler_sync_flows(has_auth, has_pagination, has_sftp,
                           has_sub_flow, has_update, has_create, entity) -> List[str]:
    flows = [
        "scheduler-flow",
        "main-flow",
        "globalConfig",
    ]
    if has_auth:
        flows.append("authenticate-flow")
    flows.append("fetch-source-flow")      # always: fetch from source system
    flows.append("fetch-target-flow")      # always: fetch from target for comparison
    flows.append("sync-flow")             # always: compare + route
    if has_update:
        flows.append("update-flow")
    if has_create:
        flows.append("create-flow")
    if has_sftp:
        flows.append("sftp-error-flow")
    flows.append("error-notification-flow")
    flows.append("update-last-run-flow")
    if has_sub_flow:
        flows.append("sub-system-flow")    # e.g. Summit AI bulk insert
    return flows


def _scheduler_extract_flows(has_auth, has_error_dump) -> List[str]:
    flows = ["scheduler-flow", "main-flow", "globalConfig", "fetch-source-flow", "push-flow"]
    if has_auth:
        flows.append("authenticate-flow")
    if has_error_dump:
        flows.append("error-notification-flow")
    flows.append("update-last-run-flow")
    return flows


def _scheduler_notify_flows(has_sftp) -> List[str]:
    flows = ["scheduler-flow", "main-flow", "globalConfig", "prepare-notification-flow"]
    if has_sftp:
        flows.append("sftp-write-flow")
    flows.append("error-notification-flow")
    return flows


def _http_sync_flows(has_auth, has_error_dump) -> List[str]:
    flows = ["api-main-flow", "globalConfig"]
    if has_auth:
        flows.append("authenticate-flow")
    flows.append("process-flow")
    flows.append("error-handler-flow")
    return flows


def _http_transform_flows() -> List[str]:
    return ["api-main-flow", "globalConfig", "transform-flow", "error-handler-flow"]


def _unknown_scaffold_flows() -> List[str]:
    return ["main-flow", "globalConfig", "error-handler-flow"]


# ── Config section lists ──────────────────────────────────────────────────────

def _scheduler_sync_configs(has_sftp, has_auth) -> List[str]:
    configs = ["source", "target"]
    if has_auth:
        configs.append("auth")
    if has_sftp:
        configs.append("sftp")
    configs.append("email")
    configs.append("scheduler")
    configs.append("os")
    return configs


def _scheduler_sync_http_configs(has_sftp) -> List[str]:
    configs = [
        "HTTP_Request_configuration",            # source system (e.g. Workday RaaS)
        "HTTP_Request_configuration-summitApex", # target Apex sys-api — MUST match config-ref in flow XML
        "HTTP_Request_configuration_summitai",   # Summit AI bulk-insert sys-api
        "HTTP_Request_configuration_email",      # email notification sys-api
    ]
    if has_sftp:
        configs.append("HTTP_Request_configuration_SFTP")
    return configs
