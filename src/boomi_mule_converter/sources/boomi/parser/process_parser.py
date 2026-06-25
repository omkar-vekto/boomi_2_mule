"""
Dell Boomi → Mule 4 — Boomi Process Parser  (v2 — real-world validated)

Fixed bugs found by running real ApexSummitAICostCenter.component through the accelerator:

  BUG-1: All shapes parsed as 'message' — root cause: parser was calling
          ET.fromstring on raw XML then using wrong element path for shapetype.
          Fix: use s.get('shapetype') directly from .findall('.//shape')

  BUG-2: Connections = 0 — root cause: looked for <connections> element which
          doesn't exist. Boomi encodes connections as <dragpoint toShape=...>
          inside each shape's <dragpoints>. Fix: iterate dragpoints per shape.

  BUG-3: Trigger always 'http' — root cause: no scheduler/start shape detection.
          Fix: detect 'start' shapetype + check passthroughaction vs schedulingaction.

  BUG-4: Groovy scripts not extracted — root cause: looked for wrong path.
          Fix: find .//dataprocessscript/script text per shape.

  BUG-5: DocCache shapes (doccacheload/remove/retrieve) not recognised.
          Fix: add to shape type map + extract docCache attribute from config.

  BUG-6: Branch (multi-arm) not handled.
          Fix: extract numBranches, map to parallel Choice/scatter-gather pattern.

  BUG-7: DocumentProperties (17 per this process!) not mapped.
          Fix: extract each documentproperty with sourcevalues for variable mapping.

  BUG-8: processroute not mapped.
          Fix: add to shape map → sub-flow-ref in IR.

  BUG-9: message shape (notify/log) not mapped.
          Fix: add to shape map → logger step.

  BUG-10: flowcontrol (forEach 1 thread) not mapped.
           Fix: detect forEachCount=1 → Mule foreach element.

New shape types found in real Boomi file and now supported:
  doccacheload, doccacheretrieve, doccacheremove → os:retrieve / os:store / os:remove
  documentproperties → set-variable (DDP/DPP)
  flowcontrol (forEach) → foreach
  catcherrors → try/error-handler
  notify → logger INFO
  message → logger INFO  
  processroute → flow-ref (sub-process call)
  branch → choice / scatter-gather
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import xml.etree.ElementTree as ET

logger = logging.getLogger("boomi.mule.boomi.parser")


@dataclass
class BoomiShape:
    shape_id:       str
    name:           str
    shape_type:     str           # canonical type from SHAPE_TYPE_MAP
    raw_type:       str = ""      # original shapetype= attribute value
    sequence:       int = 0
    config:         Dict[str, Any] = field(default_factory=dict)
    groovy_code:    Optional[str] = None
    map_fields:     List[Dict]    = field(default_factory=list)
    doc_properties: List[Dict]    = field(default_factory=list)
    cache_id:       Optional[str] = None
    branch_arms:    int = 0
    retry_count:    int = 0
    dragpoints:     List[Dict]    = field(default_factory=list)


@dataclass
class BoomiConnection:
    from_shape_id: str
    to_shape_id:   str
    label:         Optional[str] = None
    branch_id:     Optional[str] = None


@dataclass
class BoomiProcess:
    process_id:       str
    name:             str
    source_file:      str
    shapes:           List[BoomiShape]      = field(default_factory=list)
    connections:      List[BoomiConnection] = field(default_factory=list)
    properties:       Dict[str, str]        = field(default_factory=dict)
    start_shape:      Optional[str]         = None
    trigger_type:     str                   = "http"
    is_subprocess:    bool                  = False
    groovy_scripts:   List[str]             = field(default_factory=list)
    has_doc_cache:    bool                  = False
    has_try_catch:    bool                  = False
    has_foreach:      bool                  = False
    has_pagination:   bool                  = False
    cron_expression:  Optional[str]         = None
    allow_simultaneous: bool                = False
    connection_overrides: List[Dict]        = field(default_factory=list)


@dataclass
class BoomiProject:
    project_name:       str
    source_dir:         str
    processes:          List[BoomiProcess]   = field(default_factory=list)
    shared_props:       Dict[str, str]       = field(default_factory=dict)
    connection_configs: List[Dict[str, Any]] = field(default_factory=list)


class BoomiProcessParser:
    """
    Deterministic parser for Boomi .component XML files.
    Validated against real ApexSummitAICostCenter export.
    """

    # ── Boomi shapetype → canonical IR step type ──────────────────────────────
    SHAPE_TYPE_MAP: Dict[str, str] = {
        "start":              "start",
        "stop":               "stop",
        "connectoraction":    "connector",
        "dataprocess":        "dataprocess",
        "map":                "map",
        "decision":           "decision",
        "branch":             "branch",
        "flowcontrol":        "foreach",          # BUG-10 fix
        "documentproperties": "set_variable",     # BUG-7 fix
        "doccacheload":       "cache_load",       # BUG-5 fix
        "doccacheretrieve":   "cache_retrieve",   # BUG-5 fix
        "doccacheremove":     "cache_remove",     # BUG-5 fix
        "catcherrors":        "try_catch",        # BUG-4 extension
        "notify":             "logger",           # BUG-9 fix
        "message":            "logger",           # BUG-9 fix
        "processroute":       "flow_ref",         # BUG-8 fix
        "exception":          "raise_error",
        "programcall":        "program_call",
    }

    # connector actionType → HTTP method hint
    ACTION_TYPE_MAP = {
        "Get":    "GET",
        "Send":   "POST",
        "Create": "POST",
        "Update": "PUT",
        "Delete": "DELETE",
        "Query":  "GET",
        "Upsert": "PUT",
    }

    def parse_directory(self, directory: Path) -> BoomiProject:
        directory = Path(directory)
        files = (
            list(directory.rglob("*.component")) +
            list(directory.rglob("*.xml")) +
            list(directory.rglob("*.txt"))
        )
        files = [f for f in files if self._is_process_file(f)]
        logger.info(f"[BOOMI PARSER] Found {len(files)} process file(s) in {directory}")

        processes = []
        for f in files:
            try:
                proc = self.parse_file(f)
                if proc:
                    processes.append(proc)
                    logger.info(
                        f"[BOOMI PARSER] {proc.name}: "
                        f"{len(proc.shapes)} shapes, "
                        f"{len(proc.connections)} connections, "
                        f"trigger={proc.trigger_type}"
                    )
            except Exception as e:
                logger.warning(f"[BOOMI PARSER] Skipping {f.name}: {e}")

        return BoomiProject(
            project_name=directory.name,
            source_dir=str(directory),
            processes=processes,
        )

    def parse_file(self, path: Path) -> Optional[BoomiProcess]:
        path = Path(path)
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            logger.warning(f"Cannot read {path}: {e}")
            return None

        # Normalise line endings + Boomi HTML entities
        raw = raw.replace("\r\n", "\n").replace("\r", "\n")
        raw = re.sub(r"&#13;", "", raw)
        raw = re.sub(r"&#10;", " ", raw)

        try:
            root = ET.fromstring(raw)
        except ET.ParseError as e:
            logger.warning(f"[BOOMI PARSER] Parse error in {path.name}: {e}")
            return None

        return self._parse_component(root, path)

    # ── Core parsing ──────────────────────────────────────────────────────────

    def _parse_component(self, root: ET.Element, path: Path) -> Optional[BoomiProcess]:
        # Root can be <Component> or bare <process>
        name    = root.get("name") or root.get("componentId") or path.stem
        comp_id = root.get("componentId") or path.stem

        # Boomi XML wraps content inside <bns:object> with namespace
        # Try plain .//process first, then namespace-aware lookup
        BNS = 'http://api.platform.boomi.com/'
        process_el = (
            root.find('.//process') or
            root.find(f'{{{BNS}}}object/process') or
            (root if 'process' in root.tag else None)
        )
        if process_el is None:
            # Not a process component (could be ProcessRoute, webservice, map, etc.)
            # Log and skip gracefully — these are valid Boomi components but not processes
            obj_el = root.find(f'{{{BNS}}}object')
            comp_type = list(obj_el)[0].tag if (obj_el is not None and len(obj_el)) else 'unknown'
            logger.debug(f"[BOOMI PARSER] {path.name}: not a process component (type={comp_type}), skipping")
            return None

        proc = BoomiProcess(
            process_id=comp_id,
            name=name,
            source_file=str(path),
            allow_simultaneous=process_el.get("allowSimultaneous", "false") == "true",
        )

        # ── Parse shapes ─────────────────────────────────────────────────────
        # BUG-1 FIX: use .findall('.//shape') and read shapetype= directly
        all_shapes = root.findall(".//shape")
        for i, shape_el in enumerate(all_shapes):
            shape = self._parse_shape(shape_el, i)
            if shape:
                proc.shapes.append(shape)

        # ── Parse connections ─────────────────────────────────────────────────
        # BUG-2 FIX: connections are dragpoints inside each shape
        for shape_el in all_shapes:
            src_id = shape_el.get("name", "")
            dps_el = shape_el.find("dragpoints")
            if dps_el is not None:
                for dp in dps_el.findall("dragpoint"):
                    to_shape = dp.get("toShape", "")
                    if to_shape:
                        proc.connections.append(BoomiConnection(
                            from_shape_id=src_id,
                            to_shape_id=to_shape,
                            label=dp.get("text"),
                            branch_id=dp.get("identifier"),
                        ))

        # ── Aggregate metadata ───────────────────────────────────────────────
        for shape in proc.shapes:
            if shape.raw_type == "start":
                proc.start_shape = shape.shape_id
            if shape.groovy_code:
                proc.groovy_scripts.append(shape.groovy_code)
            if shape.raw_type in ("doccacheload", "doccacheretrieve", "doccacheremove"):
                proc.has_doc_cache = True
            if shape.raw_type == "catcherrors":
                proc.has_try_catch = True
            if shape.raw_type == "flowcontrol":
                proc.has_foreach = True
            # Detect pagination pattern: decision → connector loop
            if shape.raw_type == "decision" and any(
                "page" in (dp.get("text") or "").lower() or
                "next" in (dp.get("text") or "").lower()
                for dp in shape_el.findall(".//dragpoint")
                for shape_el in all_shapes
                if shape_el.get("name") == shape.shape_id
            ):
                proc.has_pagination = True

        # ── BUG-3 FIX: trigger detection ─────────────────────────────────────
        proc.trigger_type = self._detect_trigger(proc, root)

        # ── Connection overrides (for env config generation) ──────────────────
        overrides_el = root.find(".//processOverrides") or root.find(".//{http://api.platform.boomi.com/}processOverrides")
        if overrides_el is not None:
            proc.connection_overrides = self._parse_connection_overrides(overrides_el)

        return proc

    def _parse_shape(self, el: ET.Element, seq: int) -> Optional[BoomiShape]:
        raw_type = el.get("shapetype", "unknown")
        shape_id = el.get("name", f"shape_{seq}")
        label    = el.get("userlabel", "") or el.get("image", raw_type)
        canonical = self.SHAPE_TYPE_MAP.get(raw_type, raw_type)

        shape = BoomiShape(
            shape_id=shape_id,
            name=label or canonical,
            shape_type=canonical,
            raw_type=raw_type,
            sequence=seq,
        )

        # BUG-6 FIX: branch arms
        if raw_type == "branch":
            branch_el = el.find(".//branch")
            if branch_el is not None:
                shape.branch_arms = int(branch_el.get("numBranches", "2"))

        # BUG-5 FIX: doc cache IDs
        for cache_tag in ("doccacheload", "doccacheretrieve", "doccacheremove"):
            cache_el = el.find(f".//{cache_tag}")
            if cache_el is not None:
                shape.cache_id = cache_el.get("docCache")
                break

        # BUG-7 FIX: document properties (DDP/DPP)
        for dp_el in el.findall(".//documentproperty"):
            prop = {
                "name":      dp_el.get("name", ""),
                "prop_id":   dp_el.get("propertyId", ""),
                "sources":   [],
            }
            for sv in dp_el.findall(".//parametervalue"):
                src = {
                    "type":  sv.get("valueType", ""),
                    "value": sv.get("key", ""),
                }
                static_el = sv.find("staticparameter")
                if static_el is not None:
                    src["static_value"] = static_el.get("staticproperty", "")
                prop["sources"].append(src)
            shape.doc_properties.append(prop)

        # Connector action details
        conn_el = el.find(".//connectoraction")
        if conn_el is not None:
            shape.config["action_type"]    = conn_el.get("actionType", "")
            shape.config["connector_type"] = conn_el.get("connectorType", "http")
            shape.config["connection_id"]  = conn_el.get("connectionId", "")
            shape.config["http_method"]    = self.ACTION_TYPE_MAP.get(
                conn_el.get("actionType", ""), "POST"
            )

        # BUG-4 FIX: extract Groovy scripts
        for script_el in el.findall(".//dataprocessscript"):
            lang = script_el.get("language", "")
            code = script_el.findtext("script") or ""
            if code.strip():
                shape.groovy_code = code.strip()
                shape.config["script_language"] = lang
                shape.config["script_summary"]  = self._summarise_groovy(code)

        # Map shape ID
        map_el = el.find(".//map")
        if map_el is not None:
            shape.config["map_id"] = map_el.get("mapId", "")

        # Decision comparison
        dec_el = el.find(".//decision")
        if dec_el is not None:
            shape.config["comparison"] = dec_el.get("comparison", "equals")
            # Extract what fields are being compared
            left  = dec_el.find(".//decisionvalue[1]")
            right = dec_el.find(".//decisionvalue[2]")
            if left is not None:
                pe = left.find(".//profileelement")
                shape.config["decision_left"] = pe.get("elementName", "") if pe is not None else ""
            if right is not None:
                dc = right.find(".//documentcacheparameter")
                shape.config["decision_right_cache"] = dc.get("docCache", "") if dc is not None else ""

        # Process route (sub-process call)
        route_el = el.find(".//processroute")
        if route_el is not None:
            shape.config["process_id"] = route_el.get("processId", "")

        # FlowControl → forEach
        fc_el = el.find(".//flowcontrol")
        if fc_el is not None:
            shape.config["chunk_style"]    = fc_el.get("chunkStyle", "threadOnly")
            shape.config["for_each_count"] = int(fc_el.get("forEachCount", "1"))

        # Catch errors
        ce_el = el.find(".//catcherrors")
        if ce_el is not None:
            shape.config["catch_all"]    = ce_el.get("catchAll", "true") == "true"
            shape.config["retry_count"]  = int(ce_el.get("retryCount", "0"))

        # Dragpoints stored on shape (for IR edge building)
        dps_el = el.find("dragpoints")
        if dps_el is not None:
            for dp in dps_el.findall("dragpoint"):
                shape.dragpoints.append({
                    "to":         dp.get("toShape", ""),
                    "label":      dp.get("text"),
                    "identifier": dp.get("identifier"),
                })

        return shape

    # ── Trigger detection (BUG-3 fix) ────────────────────────────────────────

    def _detect_trigger(self, proc: BoomiProcess, root: ET.Element) -> str:
        # Check if the start shape has a scheduling config
        start_shape_el = None
        for el in root.findall(".//shape"):
            if el.get("shapetype") == "start":
                start_shape_el = el
                break

        if start_shape_el is not None:
            conf = start_shape_el.find("configuration")
            if conf is not None:
                if conf.find("passthroughaction") is not None:
                    # passthrough = externally triggered (scheduler, API call, etc.)
                    # Look at the process-level attribute
                    proc_el = root.find(".//process")
                    if proc_el is not None and proc_el.get("enableUserLog") is not None:
                        # Boomi scheduled processes typically have updateRunDates=true
                        if proc_el.get("updateRunDates", "false") == "true":
                            return "scheduler"
                if conf.find(".//schedulingaction") is not None:
                    return "scheduler"
                if conf.find(".//listenaction") is not None:
                    return "http"

        # Check if any connector is HTTP Server/listener type
        for el in root.findall(".//connectoraction"):
            if el.get("connectorType", "") in ("httpserver", "listener"):
                return "http"

        # Default: if process has schedulingaction anywhere
        if root.find(".//schedulingaction") is not None:
            return "scheduler"

        return "scheduler"  # Boomi batch processes are almost always scheduled

    # ── Connection override parsing ───────────────────────────────────────────

    def _parse_connection_overrides(self, el: ET.Element) -> List[Dict]:
        overrides = []
        for conn_el in el.findall(".//ConnectionOverride"):
            override = {
                "id":     conn_el.get("id", ""),
                "fields": [],
            }
            for field_el in conn_el.findall("field"):
                override["fields"].append({
                    "id":    field_el.get("id", ""),
                    "label": field_el.get("label", ""),
                    "xpath": field_el.get("xpath", ""),
                })
            overrides.append(override)
        return overrides

    # ── Utilities ─────────────────────────────────────────────────────────────

    def _summarise_groovy(self, code: str) -> str:
        """Extract a 1-line summary of what a Groovy script does."""
        code = code.strip()
        if "CC_Owner_Group" in code or "ownerGroup" in code.lower():
            return "Merge multi-value CC_Owner_Group elements into comma-separated strings"
        if "ExecutionUtil" in code:
            return "Read/write Boomi process properties via ExecutionUtil"
        if "SAXBuilder" in code or "XMLOutputter" in code:
            return "Parse and restructure XML document"
        if "dataContext.getDataCount" in code:
            return "Iterate documents in dataContext and transform"
        return code[:80].replace("\n", " ")

    def _is_process_file(self, path: Path) -> bool:
        raw = path.read_bytes()[:500].decode("utf-8", errors="replace")
        return (
            "<process " in raw or
            "shapetype=" in raw or
            "<Component " in raw or
            "bns:object" in raw
        )

# ── v2.1 Field metadata extraction ───────────────────────────────────────────
# These methods are added to BoomiProcessParser to extract entity-level metadata
# that was previously missing from the IR.




import re as _re
import json as _json
import xml.etree.ElementTree as _ET

NOISE = frozenset({
    # Boomi auth / routing / internal
    "Authorization", "CurrentProcessName", "ProcessName", "InstanceId",
    "SummitBaseURL", "NextURL", "AutoID", "ResourcePath",
    "JwtToken", "Jwttoken", "TokenTime", "ErrorDescription", "ErrorMessage",
    "VarStatus", "NotificationRequired", "Request", "Response",
    "SourceSystem", "TargetSystem", "CompositeInstanceId",
    # Structural XML noise
    "Report_Entry", "Report_Data", "CC_Owner_Group", "Owner_Group",
    "data", "metadata", "record", "results", "errors", "output",
    "Errors", "Output", "APIKEY", "apikey",
    # Too generic to be useful as a field name
    "Status", "Payload", "InputString", "Query", "TokenID", "OrgID",
    "Id", "FullLoad", "LastRunDate", "ReportCount", "workday_resourcepath",
    # Pagination / auth internal
    "nextPageURL", "jwtToken", "Nextpageurl", "Jwttoken",
    # Message-shape JSON keys that are infrastructure
    "NotificationInfoRequest", "ErrorDecsription", "ProcessId",
    "UpdateRequired", "SummitAIUser_Failed", "authenticationType",
    # Internal HR_Process pipeline fields
    "HR_Process_Status_Name", "HR_Process_Status_ErrorDescription",
    "SummitAIURI", "StatusDescription",
    # WorkOrders message payload fields (too generic)
    "Query", "Message", "TokenID", "OrgID", "OutputObject", "OutputID", "Input",
    "Rows Effected",
    # Routing-only fields
    "UpdateRequired", "FullLoad", "workday_resourcepath",
    "EmployeeHub_HR_Process_Status_Id", "EmployeeHub_HR_Process_Name",
    "EmployeeHub_HR_Process_LastRunDate", "HR_Process_Status_Id",
    "HR_Process_Status_LastRunDate", "HR_Process_Status_SourceSystem",
    "HR_Process_InstanceId", "ReportCount", "User_UniqueName",
})
NOISE_PREFIXES = (
    "DPP_Error", "DDP_Error", "DPP_Process", "DDP_Instance",
    "DPP_Notification", "meta.", "process.DPP_", "dynamicdocument.",
)
SKIP_WORDS = ("Error","Notif","Process","Instance","Token",
              "Base","Next","Auto","Resource","Summit","URI",
              "URL","API","Key","Auth","Status","Scenario",
              "SummitAI","HR_Process","authentication","Workday")


def _is_noise(name):
    if not name or len(name) < 2 or len(name) > 80:
        return True
    if name in NOISE:
        return True
    if any(name.startswith(p) for p in NOISE_PREFIXES):
        return True
    # Connector label patterns: "SFTP (Legacy) - Remote Directory", "FTP - Path"
    if " - " in name or name.startswith("SFTP") or name.startswith("FTP"):
        return True
    # Generic single-word noise and internal Boomi fields
    if name in ("Payload", "ReportCount", "workday_resourcepath", "LastRunDate",
                "jwtToken", "nextPageURL", "FullLoad", "Id", "User_UniqueName",
                "nextPage", "NextPage", "autoId"):
        return True
    # Field names with spaces are connector labels or UI display names, not fields
    if " " in name:
        return True
    if _re.match(r"^[0-9a-f\-]{20,}$", name, _re.IGNORECASE):
        return True
    if _re.match(r"^[A-Za-z0-9+/=]{35,}$", name):
        return True
    return False


def _clean(raw):
    """Strip Boomi DDP/DPP prefixes iteratively (handles nested: 'Dynamic Process Property - DPP_X')."""
    pattern = (r"^(Dynamic\s*(Document|Process)\s*Property\s*-\s*"
               r"|D[DP]P_|dynamicdocument\.|process\.D[DP]P_)")
    name = raw.strip().strip("\"\'{}[]()")
    for _ in range(3):  # up to 3 prefix layers
        stripped = _re.sub(pattern, "", name, flags=_re.IGNORECASE).strip().strip("\"\'{}[]()")
        if stripped == name:
            break
        name = stripped
    return name


def _add(raw_fields, name, is_source=True, note=""):
    name = _clean(name)
    if _is_noise(name):
        return
    if name not in raw_fields:
        raw_fields[name] = {"source": is_source, "target": not is_source, "note": note}
    else:
        if is_source:
            raw_fields[name]["source"] = True
        else:
            raw_fields[name]["target"] = True


"""
Generic field extractor — replaces KNOWN_MAP / ENTITY_FIELD_SETS approach.

Reads field information directly from the Boomi XML:
  1. profileelement paths   — field names in decision/map shapes
  2. documentproperty names — DDP/DPP names used in the process
  3. message shape payloads — literal JSON/XML showing API field structure
  4. dataprocessxslt refs   — XSLT stylesheet names (context for LLM)
  5. Groovy scripts         — getChildText(), getChild() calls
  6. connectoraction shapes — HTTP method + operation context
  7. crossrefparameter      — cross-reference table endpoint keys
  8. Entity name            — derived from process name, doc properties, or XSLT names

No hardcoded entity tables. Works for any Boomi process.
"""

import re as _re
import json as _json
import xml.etree.ElementTree as _ET
from boomi_mule_converter.ir.schema import FieldMapping


# ── Noise: internal Boomi/platform names that are NOT business fields ─────────
_NOISE = frozenset({
    # Boomi auth / token infrastructure
    'Authorization', 'Content-Type', 'apikey', 'APIKEY', 'ApiKey',
    'JwtToken', 'TokenTime', 'DPP_JwtToken', 'DPP_TokenTime',
    'Jwttoken', 'Tokentime',
    # Boomi pagination / URL plumbing
    'NextURL', 'NextPageUrl', 'Nextpageurl', 'SummitBaseURL',
    'AutoID', 'ResourcePath', 'DDP_ResourcePath', 'DDP_AutoID',
    # Boomi process metadata
    'CurrentProcessName', 'ProcessName', 'InstanceId', 'correlationId',
    'DDP_Authorization', 'DPP_ErrorDescription', 'DPP_ProcessName',
    'DPP_InstanceId', 'DDP_InstanceId', 'DDP_ProcessName',
    'DDP_HR_Process_Status_Name', 'meta.base.applicationstatusmessage',
    'VarStatus', 'ErrorDescription', 'ErrorMessage',
    # Boomi structural XML container elements
    'Report_Entry', 'Report_Data', 'CC_Owner_Group',
    'data', 'metadata', 'record', 'results',
    'Errors', 'Output', 'Response', 'Request',
    # SFTP path fields (infrastructure, not business data)
    'RemoteDirectory', 'FileName',
    # Process control / notification plumbing
    'Scenario', 'NotificationRequired',
    'SourceSystem', 'TargetSystem', 'CompositeInstanceId',
    'NotificationInfoRequest',
    # Generic noise words that appear everywhere
    'Status', 'Payload', 'InputString', 'OutputString',
    'ProcessId', 'LastRunDate',
    # SummitAI internal routing
    'SummitAIURI', 'SummitAiuri',
    # Error description variants
    'ErrorDecsription', 'HR_Process_Status_ErrorDescription',
    'HR_Process_Status_Name', 'StatusDescription',
    'SummitAIUser_Failed',
    # Authentication type
    'authenticationType',
    # Common infrastructure fields that appear in profileelement paths
    'jwtToken', 'nextPageURL', 'NextPageURL', 'Nextpageurl',
    'UpdateRequired', 'UpdaterEquired',
    # Generic API response wrapper fields (not domain fields)
    'Query', 'Message', 'OutputObject', 'OutputID', 'Input',
    'OrgID', 'TokenID', 'Rows Effected', 'RowsEffected',
    'workday_resourcepath',
    # Generic XML wrapper names
    'Name',
})

# Prefixes that mark a property as a DDP/DPP plumbing field
_INFRA_PREFIXES = (
    'DPP_', 'DDP_HR_', 'DDP_Summit', 'DDP_HR',
    'process.DPP_', 'dynamicdocument.DPP_',
    'meta.', 'dynamicdocument.Authorization',
    'SFTP (Legacy)',
)


def _is_noise(name: str) -> bool:
    """Return True if this field name is infrastructure/noise, not a business field."""
    if not name or len(name) < 2:
        return True
    if name in _NOISE:
        return True
    if any(name.startswith(p) for p in _INFRA_PREFIXES):
        return True
    # Pure numbers, UUIDs, encoded blobs, base64
    if _re.match(r'^[0-9a-f\-]{30,}$', name, _re.I):
        return True
    if _re.search(r'[+/=]{3,}', name):   # base64 API key
        return True
    if len(name) > 60:
        return True
    # Fragment strings (JSON snippet pieces that leaked through)
    if name.startswith('{') or name.startswith('"') or name.startswith("'"):
        return True
    # Endpoint keys / URLs that leaked into source_fields
    if _re.search(r'(Error saving|SummitAI|NotificationInfo)', name):
        return True
    return False


def _clean_prop_name(raw: str) -> str:
    """
    Strip 'Dynamic Document/Process Property - ' prefix and namespace prefixes.
    'Dynamic Document Property - WorkOrderId' → 'WorkOrderId'
    'dynamicdocument.WorkOrderId' → 'WorkOrderId'
    'process.DPP_WWID' → 'WWID'
    """
    name = _re.sub(
        r'^Dynamic\s*(Document|Process)\s*Property\s*[-–]\s*', '', raw, flags=_re.I
    ).strip()
    name = _re.sub(r'^(dynamicdocument|process)\.',  '', name)
    name = _re.sub(r'^D[PD]P_', '', name)
    return name.strip()


def _extract_from_profile_path(path: str) -> str:
    """
    Extract the leaf field name from a Boomi profile element path,
    preserving original casing.
    'Root/Object/Record/Object/WorkOrderId' → 'WorkOrderId'
    'Workorder Number (Root/Object/...)' → 'WorkorderNumber'
    'CostCenterCd (Report_Data/Report_Entry/CostCenterCd)' → 'CostCenterCd'
    """
    # The path has two formats:
    # Format A: 'FieldName (path/to/FieldName)' — take before the '('
    # Format B: 'path/to/FieldName' — take last segment
    if '(' in path:
        # Take the display name before the parenthesis (preserves original casing)
        name = path[:path.index('(')].strip()
        # If the display name has spaces, collapse to CamelCase
        if ' ' in name:
            name = ''.join(w[0].upper() + w[1:] for w in name.split() if w)
    else:
        # Take last segment of path
        name = path.split('/')[-1].strip()
        name = _re.sub(r'\b(Array|ArrayElement\d+|Object|Root)\b', '', name).strip()

    return name.strip()


def _fields_from_json(text: str) -> list:
    """Extract field names from a JSON string (message payload or static value)."""
    text = text.strip().strip("'\"")
    try:
        obj = _json.loads(text)
        if isinstance(obj, dict):
            return [k for k in obj.keys() if not _is_noise(k)]
    except Exception:
        pass
    # Fallback: regex for quoted keys in JSON-like text
    return [m for m in _re.findall(r'"([A-Za-z][A-Za-z0-9_]{1,50})"', text)
            if not _is_noise(m)]


def _fields_from_xml_payload(text: str) -> list:
    """Extract element names from an XML message payload."""
    tags = _re.findall(r'<([A-Za-z][A-Za-z0-9_]{1,50})[\s/>]', text)
    # Deduplicate, filter noise
    seen = set()
    result = []
    for t in tags:
        if t not in seen and not _is_noise(t):
            seen.add(t)
            result.append(t)
    return result


def _camel_to_snake(name: str) -> str:
    """WorkOrderId → work_order_id"""
    s = _re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1_\2', name)
    s = _re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', s)
    return s.lower().strip('_')


def extract_field_metadata(self, proc, root) -> dict:
    """
    Generic field extractor — reads directly from Boomi XML.

    Sources (in priority order):
      1. profileelement paths  — most reliable: explicit field names in XML
      2. documentproperty names — DDP/DPP semantic names
      3. message payloads       — JSON/XML literal structures show API schema
      4. Groovy getChildText()  — source XML field reads
      5. XSLT names             — context signal for LLM (not field names)
      6. connectoraction attrs  — HTTP method, operation context
      7. crossrefparameter      — endpoint keys

    No hardcoded entity tables. Every field name comes from the XML.
    """
    source_fields      = []   # deduplicated business field names
    target_hints       = []   # target-side field names (from JSON payloads)
    field_mappings     = []   # FieldMapping objects
    operation_types    = []   # UPDATE / CREATE / DELETE / UPSERT
    endpoint_keys      = []   # API cross-ref keys / endpoint names
    sub_process_names  = []   # sub-process IDs / names
    connector_purposes = {}   # shape_id → purpose string
    source_namespaces  = {}   # prefix → uri
    xslt_refs          = []   # XSLT stylesheet names (LLM context)

    _source_lower = set()   # case-insensitive dedup tracker

    def add_source(name: str):
        """Add field name, deduplicating case-insensitively (prefer PascalCase)."""
        if not name or _is_noise(name):
            return
        lower = name.lower()
        if lower in _source_lower:
            # Already have this field — keep PascalCase version over lowercase
            for i, existing in enumerate(source_fields):
                if existing.lower() == lower:
                    # Replace if new name has more uppercase letters (more specific)
                    if sum(c.isupper() for c in name) > sum(c.isupper() for c in existing):
                        source_fields[i] = name
                    return
            return
        _source_lower.add(lower)
        source_fields.append(name)

    def add_target(name: str):
        if name and not _is_noise(name) and name not in target_hints:
            target_hints.append(name)

    # ── 1. profileelement paths — most explicit field names ──────────────────
    for pe in root.findall('.//profileelement'):
        path = pe.get('elementName', '')
        if not path:
            continue
        name = _extract_from_profile_path(path)
        if name:
            add_source(name)

    # ── 2. documentproperty names ─────────────────────────────────────────────
    for dp in root.findall('.//documentproperty'):
        raw_name = dp.get('name', '')
        prop_id  = dp.get('propertyId', '')

        # Clean the display name
        display = _clean_prop_name(raw_name)
        add_source(display)

        # Static values — may reveal operation type or endpoint key
        for sv in dp.findall('.//staticparameter'):
            val = (sv.get('staticproperty') or '').strip()
            if not val or len(val) > 120:
                continue
            # Operation type
            if val.upper() in ('UPDATE', 'CREATE', 'DELETE', 'UPSERT'):
                if val.upper() not in operation_types:
                    operation_types.append(val.upper())
            # Endpoint key (short identifier, not a bearer token or base64)
            elif (not _is_noise(val)
                  and not _re.search(r'[+/=]{3,}', val)
                  and 10 < len(val) < 80
                  and _re.search(r'[A-Za-z]', val)):
                if val not in endpoint_keys:
                    endpoint_keys.append(val)
            # JSON fragment with field names
            elif val.startswith('{') or val.startswith('['):
                for f in _fields_from_json(val):
                    add_source(f)

    # ── 3. message shape payloads — API field structure ───────────────────────
    for shape in root.findall('.//shape[@shapetype="message"]'):
        txt = (shape.findtext('.//msgTxt') or '').strip()
        if not txt:
            continue
        if txt.startswith('{') or txt.startswith('['):
            for f in _fields_from_json(txt):
                add_source(f)
        elif txt.startswith('<'):
            for f in _fields_from_xml_payload(txt):
                add_source(f)
        # JSON inside single-quoted string (Boomi stores it that way)
        elif txt.startswith("'"):
            inner = txt.strip("'").strip()
            if inner.startswith('{') or inner.startswith('['):
                for f in _fields_from_json(inner):
                    add_source(f)

    # ── 4. Groovy scripts — source XML field reads ────────────────────────────
    for shape in proc.shapes:
        if not shape.groovy_code:
            continue
        code = shape.groovy_code

        # Namespace declarations
        for prefix, uri in _re.findall(
            r'Namespace\.getNamespace\s*\([\"\'](\w+)[\"\'],\s*[\"\']([^\"\']+)[\"\']',
            code
        ):
            source_namespaces[prefix] = uri

        # XML element reads
        for fname in _re.findall(
            r'(?:getChild|getChildText|getChildren)\s*\([\"\']([^\"\']+)[\"\']', code
        ):
            add_source(fname)

        # Dynamic property reads
        for raw in _re.findall(
            r'(?:get|set)Dynamic\w+Property\s*\([\"\']([^\"\']+)[\"\']', code
        ):
            cleaned = _clean_prop_name(raw)
            add_source(cleaned)

    # ── 5. XSLT stylesheet references — context for LLM ─────────────────────
    for x in root.findall('.//dataprocessxslt'):
        name = x.findtext('stylesheet') or ''
        if name and name not in xslt_refs:
            xslt_refs.append(name)

    # ── 6. Sub-process references ─────────────────────────────────────────────
    for pr in root.findall('.//processroute'):
        proc_id = pr.get('processId', '') or pr.get('processRouteId', '')
        if proc_id and proc_id not in sub_process_names:
            sub_process_names.append(proc_id[:20])

    # ── 7. Cross-reference parameters — endpoint keys ─────────────────────────
    for cr in root.findall('.//crossrefparameter'):
        table_id = cr.get('crossRefTableId', '')
        # Output param names can name the endpoint
        for pv in cr.findall('.//parametervalue'):
            name = pv.get('outputParamName', '')
            if name and name not in endpoint_keys and not _is_noise(name):
                endpoint_keys.append(name)

    # ── 8. Entity name — generic derivation ──────────────────────────────────
    entity_name = self._extract_entity_name_generic(
        proc.name, source_fields, xslt_refs, operation_types
    )

    # ── 9. Connector purpose — by HTTP method and position ───────────────────
    connector_shapes = [s for s in proc.shapes if s.shape_type == 'connector']
    auth_found = False
    for shape in connector_shapes:
        method   = shape.config.get('http_method', 'POST').upper()
        protocol = shape.config.get('connector_type', 'http').lower()

        if protocol in ('sftp', 'ftp'):
            connector_purposes[shape.shape_id] = 'SFTP_WRITE'
        elif protocol in ('queue', 'jms', 'amqp'):
            connector_purposes[shape.shape_id] = 'QUEUE'
        elif method == 'GET':
            connector_purposes[shape.shape_id] = 'GET_SOURCE'
        elif method == 'PUT':
            connector_purposes[shape.shape_id] = 'UPDATE'
        elif method == 'DELETE':
            connector_purposes[shape.shape_id] = 'DELETE'
        elif method == 'POST':
            # First POST with a cache nearby → AUTH; rest → CREATE or NOTIFY
            if not auth_found and proc.has_doc_cache:
                connector_purposes[shape.shape_id] = 'AUTH'
                auth_found = True
            elif 'CREATE' in operation_types:
                connector_purposes[shape.shape_id] = 'CREATE'
            else:
                connector_purposes[shape.shape_id] = 'NOTIFY'
        else:
            connector_purposes[shape.shape_id] = 'UNKNOWN'

    # ── 10. Build FieldMappings from what we extracted ───────────────────────
    # Strategy: source_fields from XML → derive target field name generically
    # Target = d_snake_case of source field name
    # If source looks like a target field already (d_ prefix) → skip
    for sf in source_fields:
        if sf.startswith('d_'):
            add_target(sf)
            continue
        snake = _camel_to_snake(sf)
        t_field = f'd_{snake}'
        add_target(t_field)
        field_mappings.append(FieldMapping(
            source_field=sf,
            target_field=t_field,
            transform_note=None,
            data_type='string',
        ))

    # Add XSLT refs as context in endpoint_keys (helps LLM understand transforms)
    for xr in xslt_refs:
        if xr not in endpoint_keys:
            endpoint_keys.append(f'xslt:{xr}')

    return {
        'source_namespace':   next(iter(source_namespaces.values()), None),
        'namespace_prefix':   next(iter(source_namespaces.keys()), None),
        'entity_name':        entity_name,
        'source_fields':      source_fields,
        'target_fields':      target_hints,
        'field_mappings':     field_mappings,
        'operation_types':    operation_types,
        'endpoint_keys':      endpoint_keys,
        'sub_process_names':  sub_process_names,
        'connector_purposes': connector_purposes,
    }


def _extract_entity_name_generic(
    self, process_name: str,
    source_fields: list,
    xslt_refs: list,
    operation_types: list,
) -> str:
    """
    Derive entity name generically from the process name and available signals.

    Priority:
    1. Process name stripping (most reliable for well-named Boomi processes)
    2. XSLT stylesheet name (verb+Entity pattern)
    3. Most common domain word in source fields (fallback)
    4. Raw process name (last resort)
    """
    import collections

    # ── 1. Process name stripping ─────────────────────────────────────────────
    name = process_name

    # Strip known vendor/platform prefixes (longest first)
    VENDOR_PREFIXES = [
        'ApexSummitAI', 'ApexSummit', 'WorkdayHR', 'WorkdayRaaS', 'Workday',
        'SummitAI', 'Summit', 'Apex', 'Boomi', 'PRC', 'prc', 'HR',
    ]
    VENDOR_PREFIXES.sort(key=len, reverse=True)
    for pfx in VENDOR_PREFIXES:
        if name.startswith(pfx):
            name = name[len(pfx):]
            break

    # Strip verb prefixes
    name = _re.sub(
        r'^(Get|Update|Create|Fetch|Send|Process|Build|Handle|Post|Load|Extract)',
        '', name
    )
    # Strip directional/layer suffixes
    name = _re.sub(
        r'(ToSummitAI|ToSummit|ToApex|ToWorkday|FromWorkday|FromSummit)$', '', name
    )
    # Strip service/pattern suffixes
    name = _re.sub(
        r'(InboundService|OutboundService|Service|Process|Integration|Flow'
        r'|API|SAPI|Sync|Extract|Terranova|Inbound|Outbound|Routing|1)$',
        '', name
    )
    name = name.strip('_').strip()

    # Clean up and validate
    name = name.strip('_').strip()
    # If we have a clean entity name (>= 3 chars, not just a preposition), use it
    if name and len(name) >= 3 and name not in (
        'To', 'From', 'In', 'Out', 'Up', 'Down', 'All', 'Ai',
    ):
        return name

    # ── 2. XSLT stylesheet name ───────────────────────────────────────────────
    for xslt in xslt_refs:
        m = _re.match(
            r'^(?:Update|Get|Create|Fetch|Post|Send|Process|Build|Handle)'
            r'([A-Z][A-Za-z]{2,})',
            xslt
        )
        if m:
            candidate = m.group(1)
            if candidate not in ('Error', 'Status', 'HR', 'Data'):
                return candidate

    # ── 3. Most common domain word in source fields ───────────────────────────
    if source_fields:
        word_freq: dict = collections.Counter()
        SKIP_WORDS = {
            'State', 'Notes', 'Type', 'Number', 'Group', 'Update', 'Required',
            'Service', 'Info', 'Data', 'Time', 'Date', 'Id', 'Cd', 'Nm',
            'Output', 'Status', 'Error', 'Legacy', 'Dynamic', 'Property',
            'Document', 'Process', 'Hub', 'Employee', 'Summit', 'Boomi',
        }
        for f in source_fields:
            words = _re.findall(r'[A-Z][a-z]+|[A-Z]+(?=[A-Z][a-z]|$)', f)
            for w in words:
                if len(w) > 3 and w not in SKIP_WORDS:
                    word_freq[w] += 1
        if word_freq:
            threshold = max(1, len(source_fields) * 0.2)
            candidates = [(w, c) for w, c in word_freq.most_common(5)
                          if c >= threshold]
            if candidates:
                # Pick the most frequent word that isn't a verb
                VERBS = {'Update', 'Create', 'Fetch', 'Get', 'Send', 'Build'}
                best = next(
                    (w for w, c in candidates if w not in VERBS),
                    candidates[0][0]
                )
                return best

    # ── 4. Last resort: use process name directly ─────────────────────────────
    return process_name


def _build_field_sets(self, groovy_fields: list, entity_name: str) -> tuple:
    """Backwards-compat shim — now unused but kept for safety."""
    return groovy_fields, [], []


def _derive_target_fields(
    self, source_fields: list, entity_name: str, operation_types: list
) -> list:
    """Backwards-compat shim."""
    return [f'd_{_camel_to_snake(f)}' for f in source_fields]


def _extract_entity_name(self, process_name: str) -> str:
    """Backwards-compat shim — delegates to generic version."""
    return self._extract_entity_name_generic(process_name, [], [], [])


# ── Patch onto BoomiProcessParser ─────────────────────────────────────────────
BoomiProcessParser.extract_field_metadata     = extract_field_metadata
BoomiProcessParser._extract_entity_name_generic = _extract_entity_name_generic
BoomiProcessParser._extract_entity_name       = _extract_entity_name
BoomiProcessParser._build_field_sets          = _build_field_sets
BoomiProcessParser._derive_target_fields      = _derive_target_fields
