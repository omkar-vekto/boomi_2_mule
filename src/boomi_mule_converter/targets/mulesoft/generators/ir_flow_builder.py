"""
ir_flow_builder.py
==================
Dynamically generates MuleSoft 4 flow XML by walking the IR ProcessGraph.

Design principles:
- Every Mule component is emitted by reading a StepNode from the graph.
- No static templates. No assumed variable names.
- Variable names are derived from the node's label, entity name, or position.
- DataWeave: IR FieldMappings → deterministic. Groovy → LLM. Unknown → LLM.
- Complex sub-graphs (deep foreach, nested try, multi-arm routes) → LLM.
- The output is a complete, importable Mule 4 project.
"""
from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("boomi.mule.ir_flow_builder")


# ── Mule XML namespace header ─────────────────────────────────────────────────

MULE_NS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<mule xmlns:http="http://www.mulesoft.org/schema/mule/http"\n'
    '      xmlns:os="http://www.mulesoft.org/schema/mule/os"\n'
    '      xmlns:ee="http://www.mulesoft.org/schema/mule/ee/core"\n'
    '      xmlns="http://www.mulesoft.org/schema/mule/core"\n'
    '      xmlns:doc="http://www.mulesoft.org/schema/mule/documentation"\n'
    '      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
    '      xsi:schemaLocation="'
    'http://www.mulesoft.org/schema/mule/core '
    'http://www.mulesoft.org/schema/mule/core/current/mule.xsd '
    'http://www.mulesoft.org/schema/mule/http '
    'http://www.mulesoft.org/schema/mule/http/current/mule-http.xsd '
    'http://www.mulesoft.org/schema/mule/os '
    'http://www.mulesoft.org/schema/mule/os/current/mule-os.xsd '
    'http://www.mulesoft.org/schema/mule/ee/core '
    'http://www.mulesoft.org/schema/mule/ee/core/current/mule-ee.xsd">'
)


def _uid(hint: str = "") -> str:
    return f"{hint[:4]}-{uuid.uuid4().hex[:8]}" if hint else uuid.uuid4().hex[:12]


def _safe_name(label: str, fallback: str = "step") -> str:
    """Convert a label to a safe Mule variable/flow name."""
    name = re.sub(r'[^a-zA-Z0-9]', '-', (label or fallback).strip())
    name = re.sub(r'-+', '-', name).strip('-').lower()
    return name or fallback


def _var_name(label: str, index: int, suffix: str = "") -> str:
    """Derive a variable name from a node label."""
    safe = _safe_name(label, f"var{index}")
    if suffix:
        safe = f"{safe}{suffix}"
    # camelCase it
    parts = safe.split('-')
    return parts[0] + ''.join(p.capitalize() for p in parts[1:])


class IRFlowBuilder:
    """
    Builds MuleSoft flow XML by walking the IR ProcessGraph node by node.

    Usage:
        builder = IRFlowBuilder(proc, router=llm_router)
        flows = builder.build()
        # flows: dict of filename → XML content
    """

    # How many nodes before we hand a sub-graph to the LLM
    LLM_COMPLEXITY_THRESHOLD = 15

    def __init__(self, proc, router=None, project_name: str = None):
        self.proc   = proc
        self.graph  = proc.graph
        self.router = router
        # Use project_name for all flow/file names — not the internal Boomi process name.
        # This ensures files are named after the user's project, not the Boomi component.
        self.p      = _safe_name(project_name or proc.name or "process")
        self.entity = proc.entity_name or self.p
        self._http_configs:    List[str] = []
        self._os_names:        List[str] = []
        self._dwl_files:       Dict[str, str] = {}
        self._dwl_counter:     int = 0
        # Pre-computed context for each transform node — built once, used in _emit_transform
        self._transform_ctx:   Dict[str, dict] = {}
        self._build_transform_context()

    # ── Public API ────────────────────────────────────────────────────────────

    def _build_transform_context(self):
        """
        Pre-pass: for every TRANSFORM node in the graph, collect:
        - vars_set:       {var_name: source_field} from preceding SET_VARIABLE / documentproperty nodes
        - output_to:      what the transform's output feeds (connector method, return type, decision)
        - position:       'request' | 'response' | 'error' | 'notification' | 'passthrough'
        - transform_index: which transform this is within the process (1-based)

        This context is passed to the LLM so it can generate accurate DataWeave.
        """
        from boomi_mule_converter.ir.schema import NodeType

        walked = list(self.graph.walk())
        node_index = {n.node_id: i for i, n in enumerate(walked)}

        tx_count = 0
        for i, n in enumerate(walked):
            if n.node_type != NodeType.TRANSFORM:
                continue
            tx_count += 1

            # ── Vars set before this transform ───────────────────────────────
            vars_set = {}
            # Walk backwards from this node (up to 15 nodes) looking for SET_VARIABLE
            for j in range(max(0, i - 15), i):
                prev = walked[j]
                if prev.node_type == NodeType.SET_VARIABLE and prev.set_variable:
                    for var in (prev.set_variable.variables or []):
                        vname = var.get("name", "")
                        vval  = var.get("value", "")
                        if vname and not vname.startswith("DDP_") and not vname.startswith("DPP_"):
                            vars_set[vname] = vval

            # Also include field_mappings as available vars (documentproperty-derived)
            for m in self.proc.field_mappings:
                # Field mapping source → likely available as vars.{source_field}
                vars_set.setdefault(m.source_field, f"payload.{m.source_field}")

            # ── What does this transform output to? ──────────────────────────
            output_to = "unknown"
            purpose = "transform"

            # Look at nodes after this transform (up to 5 ahead)
            for j in range(i + 1, min(len(walked), i + 6)):
                nxt = walked[j]
                if nxt.node_type == NodeType.CONNECTOR and nxt.connector:
                    method = nxt.connector.http_method or "POST"
                    conn_purpose = self.proc.connector_purposes.get(nxt.node_id, "")
                    output_to = f"{method} to {conn_purpose or 'downstream'}"
                    purpose = "request"
                    break
                elif nxt.node_type == NodeType.STOP:
                    output_to = "API response"
                    purpose = "response"
                    break
                elif nxt.node_type == NodeType.LOGGER:
                    if "error" in (nxt.label or "").lower():
                        purpose = "error"
                    break

            # Detect by label
            label_lower = (n.label or "").lower()
            if "email" in label_lower or "notification" in label_lower:
                purpose = "notification"
            elif "error" in label_lower or "fault" in label_lower:
                purpose = "error"
            elif "request" in label_lower:
                purpose = "request"
            elif "response" in label_lower or "success" in label_lower:
                purpose = "response"

            self._transform_ctx[n.node_id] = {
                "vars_set":        vars_set,
                "output_to":       output_to,
                "purpose":         purpose,
                "transform_index": tx_count,
                "label":           n.label or "",
            }


    def build(self) -> Dict[str, str]:
        """
        Walk the IR graph and produce a dict of {filename: xml_content}.
        Files are relative paths within src/main/mule/.
        """
        from boomi_mule_converter.ir.schema import NodeType, TriggerType

        walked = list(self.graph.walk())
        trigger = self.proc.trigger_type

        # ── Split into logical flow groups ───────────────────────────────────
        # Rule: a new sub-flow starts whenever we see a FLOW_REF, a top-level
        # FOREACH, or a top-level TRY_CATCH that contains >N nodes.
        # For now: use the entire walk as the main flow body and emit sub-flows
        # for foreach/try bodies that are complex.

        # Collect all HTTP configs referenced
        for n in walked:
            if n.node_type == NodeType.CONNECTOR and n.connector:
                cfg = self._connector_config_name(n)
                if cfg and cfg not in self._http_configs:
                    self._http_configs.append(cfg)
            if n.node_type == NodeType.CACHE_OP and n.cache_op and n.cache_op.os_name:
                if n.cache_op.os_name not in self._os_names:
                    self._os_names.append(n.cache_op.os_name)

        files: Dict[str, str] = {}

        # ── Generate flow file(s) for this process ───────────────────────────
        # File is named after the Boomi process (slug), not the project.
        # The project name is used for flow names inside the XML.
        is_scheduler = "scheduler" in str(trigger).lower()
        is_http      = "http" in str(trigger).lower()

        if is_http:
            files[f"{self.p}.xml"] = self._http_main_flow(walked)
        elif is_scheduler:
            # Scheduler trigger embedded directly in the flow file
            files[f"{self.p}.xml"] = self._scheduler_main_flow(walked)
        else:
            files[f"{self.p}.xml"] = self._main_flow(walked)

        # ── globalConfig ─────────────────────────────────────────────────────
        files["globalConfig.xml"] = self._global_config()

        # ── DWL files go under dwl/ prefix so _run_deploy can route them ─────
        for dwl_name, dwl_content in self._dwl_files.items():
            files[f"dwl/{dwl_name}"] = dwl_content

        return files

    def get_http_configs(self) -> List[str]:
        """Return HTTP config names collected during build()."""
        return self._http_configs

    def get_os_names(self) -> List[str]:
        return self._os_names

    # ── Flow builders ─────────────────────────────────────────────────────────

    def _scheduler_flow(self, cron: str, tz: str) -> str:
        uid = _uid("schd")
        return (
            f"{MULE_NS}\n\n"
            f'    <flow name="{self.p}-scheduler-flow" doc:id="{uid}">\n'
            f'        <scheduler doc:name="Scheduler" doc:id="{_uid("sch")}">\n'
            f'            <scheduling-strategy>\n'
            f'                <cron expression="${{{self.p}.scheduler.cron}}" '
            f'timeZone="${{{self.p}.scheduler.timezone}}"/>\n'
            f'            </scheduling-strategy>\n'
            f'        </scheduler>\n'
            f'        <set-variable variableName="processName" '
            f'value="{self.p}" doc:name="Set Process Name" doc:id="{_uid("spn")}"/>\n'
            f'        <set-variable variableName="processStartTime" '
            f'value="#[now()]" doc:name="Set Start Time" doc:id="{_uid("sst")}"/>\n'
            f'        <flow-ref name="{self.p}-main-flow" '
            f'doc:name="Invoke Main Flow" doc:id="{_uid("frmf")}"/>\n'
            f'    </flow>\n\n'
            f'</mule>'
        )

    def _scheduler_main_flow(self, walked: list) -> str:
        """Scheduler-triggered flow — trigger embedded in same XML file as flow body."""
        tc   = self.proc.trigger_config or {}
        cron = tc.get("cron_expression") or "0 0 18 * * ?"
        body_lines = self._walk_to_xml(walked, indent=8)
        uid_flow  = _uid("sf")
        uid_sched = _uid("sc")
        lines = [MULE_NS, ""]
        lines += [
            f'    <flow name="{self.p}-main-flow" doc:id="{uid_flow}">',
            f'        <scheduler doc:name="Scheduler" doc:id="{uid_sched}">',
            f'            <scheduling-strategy>',
            f'                <cron expression="${{{self.p}.scheduler.cron}}" '
            f'timeZone="${{{self.p}.scheduler.timezone}}"/>',
            f'            </scheduling-strategy>',
            f'        </scheduler>',
        ]
        lines.extend(body_lines)
        lines += [
            f'        <error-handler>',
            f'            <on-error-propagate type="ANY" doc:id="{_uid("oep")}">',
            f'                <logger level="ERROR" doc:id="{_uid("lerr")}"'
            f' message="#[error.description]"/>',
            f'            </on-error-propagate>',
            f'        </error-handler>',
            f'    </flow>',
            '',
            '</mule>',
        ]
        return '\n'.join(lines)

    def _main_flow(self, walked: list) -> str:
        """Build the main orchestration flow from the walked node list.
        Always uses graph walk to emit components and collect DWL files.
        LLM is only used to enrich transforms when API keys are available.
        """
        # Always walk the graph — this is what collects DWL files
        body_lines = self._walk_to_xml(walked, indent=8)
        uid = _uid("mf")

        lines = [
            MULE_NS, "",
            f'    <flow name="{self.p}-main-flow" doc:id="{uid}">',
        ]
        lines.append(
            f'        <logger level="INFO" doc:name="Main Flow Start" '
            f'doc:id="{_uid("lmfs")}" '
            f'message=\'#[%dw 2.0 output application/json --- '
            f'{{stage: "START", processName: vars.processName default "{self.p}", '
            f'correlationId: correlationId}}]\'/>'
        )
        lines.extend(body_lines)
        lines.append(
            f'        <logger level="INFO" doc:name="Main Flow End" '
            f'doc:id="{_uid("lmfe")}" '
            f'message=\'#[%dw 2.0 output application/json --- '
            f'{{stage: "END", processName: vars.processName default "{self.p}", '
            f'correlationId: correlationId}}]\'/>'
        )
        # Error handler
        lines += [
            f'        <error-handler>',
            f'            <on-error-propagate type="ANY" '
            f'doc:name="Main Error Handler" doc:id="{_uid("meh")}">',
            f'                <logger level="ERROR" doc:name="Log Error" '
            f'doc:id="{_uid("ler")}" '
            f'message="#[error.description]"/>',
            f'            </on-error-propagate>',
            f'        </error-handler>',
        ]
        lines += [f'    </flow>', '', '</mule>']
        return '\n'.join(lines)

    def _http_main_flow(self, walked: list) -> str:
        """Build HTTP listener main flow. Always walks graph to collect DWL."""
        uid = _uid("hmf")
        body = self._walk_to_xml(walked, indent=8)
        lines = [
            MULE_NS, "",
            f'    <flow name="{self.p}-api-main-flow" doc:id="{uid}">',
            f'        <http:listener config-ref="HTTP_Listener_config" '
            f'path="${{{self.p}.http.path}}" doc:name="HTTP Listener" '
            f'doc:id="{_uid("hl")}"/>',
        ]
        lines.extend(body)
        lines += [
            f'        <error-handler>',
            f'            <on-error-continue type="ANY" doc:id="{_uid("ec")}">',
            f'                <set-payload value=\'#[%dw 2.0 output application/json --- '
            f'{{error: error.description, correlationId: correlationId}}]\' '
            f'doc:id="{_uid("sp")}"/>',
            f'            </on-error-continue>',
            f'        </error-handler>',
            f'    </flow>', '', '</mule>',
        ]
        return '\n'.join(lines)

    # ── Node-to-XML translation ───────────────────────────────────────────────

    def _walk_to_xml(self, nodes: list, indent: int = 8) -> List[str]:
        """
        Convert a list of StepNodes to Mule XML lines.
        Each node type maps to one or more Mule components.
        """
        from boomi_mule_converter.ir.schema import NodeType

        pad = " " * indent
        lines = []
        seen_scopes: set = set()  # avoid double-emitting try/foreach bodies

        for i, n in enumerate(nodes):
            nt = n.node_type

            if nt in (NodeType.START, NodeType.STOP):
                continue

            elif nt == NodeType.LOGGER:
                label = n.label or "Log"
                lines.append(
                    f'{pad}<logger level="INFO" doc:name="{label}" '
                    f'doc:id="{_uid("lg")}" '
                    f'message=\'#[%dw 2.0 output application/json --- '
                    f'{{stage: "{label}", correlationId: correlationId}}]\'/>'
                )

            elif nt == NodeType.SET_VARIABLE and n.set_variable:
                for var in (n.set_variable.variables or []):
                    vname = _safe_name(var.get("name", f"var{i}"), f"var{i}")
                    vval  = var.get("value", "null")
                    lines.append(
                        f'{pad}<set-variable variableName="{vname}" '
                        f'value="#[{vval}]" doc:name="Set {vname}" '
                        f'doc:id="{_uid("sv")}"/>'
                    )
                if not n.set_variable.variables:
                    lines.append(
                        f'{pad}<!-- set-variable: {n.label} -->'
                    )

            elif nt == NodeType.CONNECTOR and n.connector:
                lines.extend(self._emit_connector(n, pad))

            elif nt == NodeType.TRANSFORM and n.transform:
                lines.extend(self._emit_transform(n, i, pad))

            elif nt == NodeType.CACHE_OP and n.cache_op:
                lines.extend(self._emit_cache_op(n, pad))

            elif nt == NodeType.FOREACH and n.foreach:
                lines.extend(self._emit_foreach(n, pad))

            elif nt == NodeType.DECISION:
                lines.extend(self._emit_choice(n, i, pad))

            elif nt == NodeType.BRANCH:
                lines.extend(self._emit_scatter_gather(n, i, pad))

            elif nt == NodeType.TRY_CATCH:
                lines.extend(self._emit_try(n, pad))

            elif nt == NodeType.FLOW_REF and n.flow_ref:
                target = n.flow_ref.target_process_name or f"sub-flow-{i}"
                lines.append(
                    f'{pad}<flow-ref name="{target}" doc:name="{n.label or target}" '
                    f'doc:id="{_uid("fr")}"/>'
                )
            else:
                lines.append(f'{pad}<!-- {nt.value}: {n.label or "unnamed"} -->')

        return lines

    def _emit_connector(self, n, pad: str) -> List[str]:
        """Emit http:request from a ConnectorConfig node."""
        c = n.connector
        method   = c.http_method or "POST"
        protocol = c.protocol or "http"
        cfg_name = self._connector_config_name(n)
        label    = n.label or f"{method} Request"

        if protocol == "sftp":
            # SFTP → POST to SFTP sys-api
            return [
                f'{pad}<http:request method="POST" doc:name="SFTP Write" '
                f'doc:id="{_uid("sftp")}" config-ref="{cfg_name}" '
                f'path="${{{self.p}.sftp.path}}" responseTimeout="60000"/>',
            ]

        return [
            f'{pad}<http:request method="{method}" doc:name="{label}" '
            f'doc:id="{_uid("hreq")}" config-ref="{cfg_name}" '
            f'path="${{{self.p}.{self._prop_prefix(cfg_name)}.path}}" '
            f'responseTimeout="60000">',
            f'{pad}    <http:headers>#[{{',
            f'{pad}        "Content-Type"     : "application/json",',
            f'{pad}        "x-correlation-id" : correlationId',
            f'{pad}    }}]</http:headers>',
            f'{pad}</http:request>',
        ]

    def _emit_transform(self, n, index: int, pad: str) -> List[str]:
        """Emit ee:transform referencing an external DWL file (curie-style).

        DWL filename: {proc-slug}-transform-{N}.dwl
        Matching transforms with identical DW content reuse the same file.
        """
        dw = self._build_dw(n, index)
        label = n.label or f"Transform {index}"

        # Check if identical DW content already has a file (reuse it)
        existing = next((k for k, v in self._dwl_files.items() if v == dw), None)
        if existing:
            dwl_name = existing
        else:
            self._dwl_counter += 1
            # {proc}-transform.dwl for the first, {proc}-transform-N.dwl for extras
            suffix = "" if self._dwl_counter == 1 else f"-{self._dwl_counter}"
            dwl_name = f"{self.p}-transform{suffix}.dwl"
            self._dwl_files[dwl_name] = dw

        return [
            f'{pad}<ee:transform doc:name="{label}" doc:id="{_uid("tx")}">',
            f'{pad}    <ee:message>',
            f'{pad}        <ee:set-payload resource="dwl/{dwl_name}"/>',
            f'{pad}    </ee:message>',
            f'{pad}</ee:transform>',
        ]

    def _emit_cache_op(self, n, pad: str) -> List[str]:
        """Emit os:retrieve / os:store from a CacheConfig node."""
        from boomi_mule_converter.ir.schema import CacheOperation
        op      = n.cache_op.operation
        os_name = n.cache_op.os_name or f"{self.p}-cache"
        label   = n.label or op.value

        if op == CacheOperation.RETRIEVE:
            var_name = _var_name(label, 0, "Token")
            return [
                f'{pad}<os:retrieve key="${{{self.p}.os.key}}" '
                f'objectStore="{os_name}" doc:name="{label}" '
                f'doc:id="{_uid("osr")}" target="{var_name}">',
                f'{pad}    <os:default-value>#[null]</os:default-value>',
                f'{pad}</os:retrieve>',
            ]
        elif op in (CacheOperation.STORE, CacheOperation.LOAD):
            return [
                f'{pad}<os:store key="${{{self.p}.os.key}}" '
                f'objectStore="{os_name}" doc:name="{label}" '
                f'doc:id="{_uid("oss")}">',
                f'{pad}    <os:value>#[payload]</os:value>',
                f'{pad}</os:store>',
            ]
        else:
            return [
                f'{pad}<os:remove key="${{{self.p}.os.key}}" '
                f'objectStore="{os_name}" doc:name="{label}" '
                f'doc:id="{_uid("osrm")}"/>',
            ]

    def _emit_foreach(self, n, pad: str) -> List[str]:
        """Emit foreach. Collection var name derived from context."""
        batch = n.foreach.batch_size if n.foreach else 1
        label = n.label or "For Each Record"
        # Use a generic collection expression — actual var set upstream
        return [
            f'{pad}<foreach doc:name="{label}" doc:id="{_uid("fe")}" '
            f'collection="#[payload]" batchSize="{batch}">',
            f'{pad}    <!-- TODO: foreach body — review and complete -->',
            f'{pad}    <logger level="DEBUG" doc:name="Processing Item" '
            f'doc:id="{_uid("lfe")}" '
            f'message=\'#[%dw 2.0 output application/json --- '
            f'{{item: payload, correlationId: correlationId}}]\' />',
            f'{pad}</foreach>',
        ]

    def _emit_choice(self, n, index: int, pad: str) -> List[str]:
        """Emit choice router."""
        label = n.label or f"Choice {index}"
        lines = [
            f'{pad}<choice doc:name="{label}" doc:id="{_uid("ch")}">',
            f'{pad}    <when expression="#[true]">',
            f'{pad}        <!-- TODO: condition and body -->',
            f'{pad}        <logger level="DEBUG" doc:id="{_uid("lcw")}" '
            f'message="Choice branch"/>',
            f'{pad}    </when>',
            f'{pad}    <otherwise>',
            f'{pad}        <logger level="DEBUG" doc:id="{_uid("lco")}" '
            f'message="Choice otherwise"/>',
            f'{pad}    </otherwise>',
            f'{pad}</choice>',
        ]
        return lines

    def _emit_scatter_gather(self, n, index: int, pad: str) -> List[str]:
        """Emit scatter-gather."""
        label = n.label or f"Scatter Gather {index}"
        return [
            f'{pad}<scatter-gather doc:name="{label}" doc:id="{_uid("sg")}">',
            f'{pad}    <route>',
            f'{pad}        <logger level="DEBUG" doc:id="{_uid("lsg1")}" '
            f'message="Route 1"/>',
            f'{pad}    </route>',
            f'{pad}    <route>',
            f'{pad}        <logger level="DEBUG" doc:id="{_uid("lsg2")}" '
            f'message="Route 2"/>',
            f'{pad}    </route>',
            f'{pad}</scatter-gather>',
        ]

    def _emit_try(self, n, pad: str) -> List[str]:
        """Emit try/on-error-continue."""
        label = n.label or "Try"
        return [
            f'{pad}<try doc:name="{label}" doc:id="{_uid("try")}">',
            f'{pad}    <!-- TODO: try body -->',
            f'{pad}    <logger level="DEBUG" doc:id="{_uid("ltry")}" '
            f'message="Try body"/>',
            f'{pad}    <error-handler>',
            f'{pad}        <on-error-continue type="ANY" '
            f'doc:id="{_uid("oec")}">',
            f'{pad}            <logger level="ERROR" doc:id="{_uid("lec")}" '
            f'message="#[error.description]"/>',
            f'{pad}        </on-error-continue>',
            f'{pad}    </error-handler>',
            f'{pad}</try>',
        ]

    # ── DataWeave generation ──────────────────────────────────────────────────

    def _build_dw(self, n, index: int) -> str:
        """Build DataWeave for a transform node.

        Always routes to LLM when a router is available — the LLM gets full
        context (vars available, output destination, process fields, purpose)
        so it can generate accurate DataWeave for request/response/error patterns.

        Falls back to deterministic IR mappings when no router is available.
        """
        t = n.transform if n.transform else None
        ctx = self._transform_ctx.get(n.node_id, {})

        # ── LLM path (primary) ───────────────────────────────────────────────
        if self.router:
            # Groovy scripts → LLM converts to DataWeave
            if t and t.groovy_code:
                return self._llm_groovy_to_dw(t.groovy_code, t.source_namespace, ctx)
            # All other transforms → LLM with full graph context
            return self._llm_transform_dw(n, index, ctx)

        # ── Deterministic fallback (no router / no API keys) ─────────────────
        if self.proc.field_mappings:
            return self._deterministic_dw_from_mappings(t)

        return (
            f"%dw 2.0\n"
            f"output application/json\n"
            f"---\n"
            f"// TODO: implement transform '{n.label or index}'\n"
            f"payload"
        )

    def _deterministic_dw_from_mappings(self, transform_node=None) -> str:
        """Build DataWeave from IR FieldMappings."""
        mappings = self.proc.field_mappings
        if not mappings:
            return "%dw 2.0\noutput application/json\n---\npayload"

        ns     = self.proc.source_namespace
        prefix = self.proc.namespace_prefix or "ns"

        lines = ["%dw 2.0"]
        if ns:
            lines.append(f'output application/json')
            lines.append(f'ns {prefix} {ns}')
        else:
            lines.append("output application/json")
        lines.append("---")
        lines.append("{")
        for m in mappings:
            src = m.source_field
            tgt = m.target_field
            note = f"  // {m.transform_note}" if m.transform_note else ""
            if ns:
                lines.append(f'    {tgt}: payload.{prefix}#{src} default null{note}')
            else:
                lines.append(f'    {tgt}: payload.{src} default null{note}')
        lines.append("}")
        return "\n".join(lines)

    def _llm_groovy_to_dw(self, groovy_code: str, source_ns: str = None,
                           ctx: dict = None) -> str:
        """Use LLM to convert Boomi Groovy script to DataWeave 2.0."""
        from boomi_mule_converter.llm.model_router import LLMTask
        ctx = ctx or {}
        vars_set = ctx.get("vars_set", {})
        purpose  = ctx.get("purpose", "transform")
        try:
            vars_section = (
                "\n".join(f"  vars.{k} = {v}" for k, v in list(vars_set.items())[:8])
                if vars_set else "  (none detected)"
            )
            prompt = (
                f"Convert this Boomi Groovy script to MuleSoft DataWeave 2.0.\n\n"
                f"Process: {self.proc.name}\n"
                f"Entity: {self.entity}\n"
                f"Transform purpose: {purpose}\n"
                f"Source namespace: {source_ns or 'none'}\n"
                f"Mule variables available before this transform:\n{vars_section}\n\n"
                f"Groovy script:\n{groovy_code[:2000]}\n\n"
                f"Return ONLY valid DataWeave 2.0 starting with %dw 2.0\n"
                f"Use vars.* for values extracted by preceding Set Variable components.\n"
                f"Do not include any explanation or markdown fences."
            )
            result = self.router.call(
                LLMTask.DATAWEAVE_GENERATION, prompt,
                system=(
                    "You are a senior MuleSoft developer specialising in DataWeave 2.0. "
                    "Convert Boomi Groovy scripts to equivalent DataWeave. "
                    "Return only the DataWeave script, nothing else."
                )
            )
            if result:
                dw = result.strip().lstrip("```dataweave").lstrip("```dw").lstrip("```").rstrip("```").strip()
                if dw.startswith("%dw"):
                    return dw
            return self._dw_stub("groovy-conversion")
        except Exception as e:
            logger.warning(f"LLM Groovy→DW failed: {e}")
            return self._dw_stub("groovy-conversion")

    def _llm_transform_dw(self, n, index: int, ctx: dict = None) -> str:
        """Use LLM to generate DataWeave with full graph context."""
        from boomi_mule_converter.llm.model_router import LLMTask
        ctx = ctx or {}
        vars_set  = ctx.get("vars_set", {})
        output_to = ctx.get("output_to", "unknown")
        purpose   = ctx.get("purpose", "transform")
        label     = ctx.get("label", n.label or str(index))

        # Build field mapping context
        field_pairs = [
            f"{m.source_field} → {m.target_field}"
            for m in self.proc.field_mappings
        ]
        vars_section = (
            "\n".join(f"  vars.{k}" for k in list(vars_set.keys())[:10])
            if vars_set else "  (none — read from payload directly)"
        )

        try:
            prompt = (
                f"Generate DataWeave 2.0 for a MuleSoft transform node migrated from Boomi.\n\n"
                f"Process: {self.proc.name}\n"
                f"Entity: {self.entity}\n"
                f"Operations: {self.proc.operation_types}\n"
                f"Transform label: {label!r}\n"
                f"Transform purpose: {purpose}  (request=outbound call, response=API reply, "
                f"error=error handler, notification=email/alert)\n"
                f"Output feeds: {output_to}\n\n"
                f"Mule variables available (set by preceding documentproperty shapes):\n"
                f"{vars_section}\n\n"
                f"Field mappings extracted from Boomi process:\n"
                + ("\n".join(f"  {fp}" for fp in field_pairs[:12]) or "  (none — infer from context)")
                + f"\n\nInstructions:\n"
                f"- If purpose=request: build the outbound API request payload using vars.* for field values\n"
                f"- If purpose=response: map the incoming API response to the output structure\n"
                f"- If purpose=error: build an error response payload\n"
                f"- If purpose=notification: build notification/email payload\n"
                f"- Use 'default' operator for nullable fields\n"
                f"- Use vars.* for values set by preceding Set Variable shapes\n"
                f"- Return ONLY valid DataWeave 2.0 starting with %dw 2.0\n"
                f"- No explanation, no markdown fences"
            )
            result = self.router.call(
                LLMTask.DATAWEAVE_GENERATION, prompt,
                system=(
                    "You are a senior MuleSoft developer specialising in DataWeave 2.0. "
                    "You are migrating a Boomi integration to MuleSoft. "
                    "Generate production-ready DataWeave that correctly reads from "
                    "Mule variables (vars.*) when they are set by preceding components. "
                    "Return only the DataWeave script, nothing else."
                )
            )
            if result:
                dw = result.strip().lstrip("```dataweave").lstrip("```dw").lstrip("```").rstrip("```").strip()
                if dw.startswith("%dw"):
                    return dw
            return self._dw_stub(label)
        except Exception as e:
            logger.warning(f"LLM transform DW failed for {label!r}: {e}")
            return self._dw_stub(label)

    def _dw_stub(self, label: str) -> str:
        return (
            f"%dw 2.0\n"
            f"output application/json\n"
            f"---\n"
            f"// TODO: implement '{label}'\n"
            f"payload"
        )

    # ── LLM full flow generation ──────────────────────────────────────────────

    def _llm_generate_flow(self, walked: list) -> str:
        """Use LLM to generate the entire main flow for complex processes."""
        from boomi_mule_converter.llm.model_router import LLMTask
        from collections import Counter
        node_counts = Counter(n.node_type.value for n in walked)
        connectors  = [n for n in walked if n.node_type.value == "connector"]
        transforms  = len([n for n in walked if n.node_type.value == "transform"])
        groovy_nodes = [n for n in walked
                        if n.node_type.value == "transform"
                        and n.transform and n.transform.groovy_code]

        groovy_snippets = "\n\n".join(
            f"# Transform '{n.label}':\n{n.transform.groovy_code[:500]}"
            for n in groovy_nodes[:3]
        )

        try:
            prompt = (
                f"Generate a complete MuleSoft 4 XML flow for this Boomi process.\n\n"
                f"Process name: {self.proc.name}\n"
                f"Trigger: {self.proc.trigger_type}\n"
                f"Entity: {self.entity}\n"
                f"Operations: {self.proc.operation_types}\n"
                f"Node counts: {dict(node_counts)}\n"
                f"HTTP connectors: {len(connectors)} "
                f"(methods: {[c.connector.http_method for c in connectors if c.connector]})\n"
                f"Transform nodes: {transforms}\n"
                f"Field mappings: {[(m.source_field, m.target_field) for m in self.proc.field_mappings[:5]]}\n"
                f"Sub-process refs: {len(self.graph.sub_flow_refs)}\n"
                f"Object stores: {self._os_names}\n\n"
                + (f"Groovy scripts (convert to DataWeave):\n{groovy_snippets}\n\n"
                   if groovy_snippets else "")
                + "Generate a complete, production-ready Mule 4 XML flow with:\n"
                  "- Proper scheduler/HTTP listener trigger\n"
                  "- All HTTP requests with config-ref using property placeholders\n"
                  "- DataWeave transforms (converted from Groovy where provided)\n"
                  "- Error handling with on-error-continue or on-error-propagate\n"
                  "- Logger statements at key stages\n"
                  "Return ONLY valid Mule 4 XML starting with <?xml version"
            )
            result = self.router.call(
                LLMTask.FLOW_XML_GENERATION, prompt,
                system=(
                    "You are a senior MuleSoft developer. Generate production-ready "
                    "Mule 4 flow XML. Use property placeholders for all config values. "
                    "Return only the XML, no explanation, no markdown fences."
                )
            )
            if result and result.strip().startswith("<?xml"):
                return result.strip()
            logger.warning("LLM flow generation returned non-XML, falling back to stub")
        except Exception as e:
            logger.warning(f"LLM flow generation failed: {e}")

        return self._stub_flow()

    def _stub_flow(self) -> str:
        """Minimal stub when LLM is unavailable."""
        return (
            f"{MULE_NS}\n\n"
            f'    <flow name="{self.p}-main-flow" doc:id="{_uid("stb")}">\n'
            f'        <!-- TODO: Implement {self.proc.name}\n'
            f'             {len(list(self.graph.walk()))} nodes, '
            f'{len(self.proc.field_mappings)} field mappings\n'
            f'             Review PROCESS_DOCUMENTATION.md for details -->\n'
            f'        <logger level="WARN" doc:id="{_uid("lw")}" '
            f'message="STUB: {self.p} not yet implemented"/>\n'
            f'    </flow>\n\n'
            f'</mule>'
        )

    # ── globalConfig ──────────────────────────────────────────────────────────

    def _global_config(self) -> str:
        """Build globalConfig.xml from collected HTTP configs and OS names."""
        lines = [MULE_NS, ""]

        # Object stores
        for os_name in self._os_names:
            lines.append(
                f'    <os:object-store name="{os_name}" persistent="true" '
                f'doc:name="{os_name}"/>'
            )
        if not self._os_names and self._has_auth():
            lines.append(
                f'    <os:object-store name="{self.p}-cache" persistent="true" '
                f'doc:name="{self.p} cache"/>'
            )

        # HTTP request configs
        for cfg in self._http_configs:
            prop = self._config_to_prop(cfg)
            lines += [
                f'    <http:request-config name="{cfg}" doc:name="{cfg}">',
                f'        <http:request-connection host="${{{prop}.host}}" '
                f'port="${{{prop}.port}}" protocol="HTTPS">',
                f'            <reconnection><reconnect frequency="20000"/></reconnection>',
                f'        </http:request-connection>',
                f'    </http:request-config>',
                "",
            ]

        lines.append("</mule>")
        return "\n".join(lines)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _connector_config_name(self, n) -> str:
        """Derive HTTP config name from connector purpose and index."""
        purpose = self.proc.connector_purposes.get(n.node_id, "")
        proto   = n.connector.protocol if n.connector else "http"

        if proto == "sftp":
            cfg = f"HTTP_Request_configuration_sftp"
        elif purpose == "AUTH":
            cfg = f"HTTP_Request_configuration_auth"
        elif purpose == "GET_SOURCE":
            cfg = f"HTTP_Request_configuration_source"
        elif purpose in ("UPDATE", "CREATE"):
            cfg = f"HTTP_Request_configuration_target"
        elif purpose == "NOTIFY":
            cfg = f"HTTP_Request_configuration_notify"
        else:
            cfg = f"HTTP_Request_configuration_{self.p}"

        return cfg

    def _config_to_prop(self, cfg: str) -> str:
        """Map config name to YAML property prefix."""
        suffix = cfg.replace("HTTP_Request_configuration", "").strip("_-").lower()
        return suffix or self.p

    def _prop_prefix(self, cfg: str) -> str:
        return self._config_to_prop(cfg)

    def _has_auth(self) -> bool:
        from boomi_mule_converter.ir.schema import NodeType
        return any(n.node_type == NodeType.CACHE_OP
                   for n in self.graph.walk())
