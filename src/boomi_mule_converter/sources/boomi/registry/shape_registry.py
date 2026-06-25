"""
Dell Boomi → Mule 4 — Boomi Shape Registry
Maps Boomi process shapes (connector types, step types) to IR equivalents.
Deterministic — zero LLM calls.

Boomi uses "shapes" (visual components in a process) with connector types.
This registry is the single source of truth for:
  - shape_type → IR step_type
  - connector_type → IR protocol
  - complexity weight per shape type
  - whether a shape requires AI assistance
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("boomi.mule.boomi.registry")


@dataclass
class ShapeMapping:
    """Describes how a Boomi shape maps to the IR."""
    ir_step_type:      str           # receive | transform | call | reply | decision | loop | parallel | catch
    ir_protocol:       Optional[str] = None   # http | jdbc | jms | ftp | sftp | kafka | file | timer
    complexity_weight: int = 1       # 1–5, used in complexity scoring
    requires_ai:       bool = False  # True = AI needed for code generation
    manual_flag:       bool = False  # True = always manual intervention
    notes:             str = ""


# ── Built-in registry (overridden by config/boomi_palette_mapping.json) ───────

BUILTIN_REGISTRY: Dict[str, ShapeMapping] = {
    # ── Connector shapes ──────────────────────────────────────────────────────
    "connector.http.client":          ShapeMapping("call",      "http",   2, False),
    "connector.http.server":          ShapeMapping("receive",   "http",   1, False),
    "connector.database.query":       ShapeMapping("call",      "jdbc",   2, False),
    "connector.database.execute":     ShapeMapping("call",      "jdbc",   2, False),
    "connector.database.storedproc":  ShapeMapping("call",      "jdbc",   3, False),
    "connector.jms.send":             ShapeMapping("call",      "jms",    2, False),
    "connector.jms.receive":          ShapeMapping("receive",   "jms",    1, False),
    "connector.ftp.get":              ShapeMapping("call",      "ftp",    2, False),
    "connector.ftp.send":             ShapeMapping("call",      "ftp",    2, False),
    "connector.sftp.get":             ShapeMapping("call",      "sftp",   2, False),
    "connector.sftp.send":            ShapeMapping("call",      "sftp",   2, False),
    "connector.disk.get":             ShapeMapping("receive",   "file",   1, False),
    "connector.disk.send":            ShapeMapping("call",      "file",   1, False),
    "connector.soap.client":          ShapeMapping("call",      "soap",   3, True,  notes="SOAP → HTTP; needs AI for WSDL mapping"),
    "connector.soap.server":          ShapeMapping("receive",   "soap",   2, True,  notes="SOAP server → RAML/REST conversion"),
    "connector.atom.queue":           ShapeMapping("call",      "jms",    2, False, notes="Boomi Atom Queue → JMS or Anypoint MQ"),
    "connector.kafka":                ShapeMapping("call",      "kafka",  2, False),
    "connector.salesforce":           ShapeMapping("call",      "http",   3, True,  notes="Salesforce connector → Salesforce Mule connector"),
    "connector.sap":                  ShapeMapping("call",      "http",   4, True,  True, "SAP connector needs SAP Mule connector — manual config"),
    "connector.netsuite":             ShapeMapping("call",      "http",   3, True,  notes="NetSuite → HTTP or NetSuite Mule connector"),
    "connector.as2":                  ShapeMapping("call",      "http",   4, True,  True, "AS2/EDI — manual intervention required"),
    "connector.ediX12":               ShapeMapping("call",      "http",   5, True,  True, "X12 EDI — manual; no direct Mule equivalent"),
    "connector.ediFlatFile":          ShapeMapping("transform", None,     4, True,  True, "EDI flat file — manual mapping"),
    "connector.amazons3":             ShapeMapping("call",      "http",   2, True,  notes="S3 → Mule Amazon S3 connector"),
    "connector.amazonsqs":            ShapeMapping("call",      "jms",    2, False, notes="SQS → Anypoint MQ or JMS"),
    "connector.azureservicebus":      ShapeMapping("call",      "jms",    2, False),
    "connector.rabbitmq":             ShapeMapping("call",      "amqp",   2, False),
    "connector.mongodb":              ShapeMapping("call",      "http",   3, True,  notes="MongoDB → Mule MongoDB connector"),
    "connector.ldap":                 ShapeMapping("call",      "http",   3, True,  notes="LDAP — needs custom HTTP or Mule connector"),
    "connector.mail.imap":            ShapeMapping("receive",   "http",   2, True,  notes="Email receive — Mule email connector"),
    "connector.mail.smtp":            ShapeMapping("call",      "http",   2, True,  notes="Email send — Mule email connector"),

    # ── Transformation shapes ─────────────────────────────────────────────────
    "map":                            ShapeMapping("transform", None, 3, True,  notes="Boomi map → DataWeave; complexity by field count"),
    "map.groovy":                     ShapeMapping("transform", None, 4, True,  notes="Groovy map → DataWeave; AI needed"),
    "map.javascript":                 ShapeMapping("transform", None, 4, True,  notes="JS map → DataWeave; AI needed"),
    "map.xslt":                       ShapeMapping("transform", None, 3, True,  notes="XSLT → DataWeave"),
    "message":                        ShapeMapping("transform", None, 1, False, notes="Simple message set — deterministic"),
    "dataprofiling":                  ShapeMapping("transform", None, 2, False, notes="Data profiling → logger"),
    "cleanse":                        ShapeMapping("transform", None, 3, True,  notes="Data cleanse → DataWeave filter"),

    # ── Flow control shapes ───────────────────────────────────────────────────
    "decision":                       ShapeMapping("decision",  None, 2, False),
    "branch":                         ShapeMapping("parallel",  None, 2, False),
    "route":                          ShapeMapping("decision",  None, 2, False, notes="Route → Choice router"),
    "try_catch":                      ShapeMapping("catch",     None, 2, False),
    "exception":                      ShapeMapping("catch",     None, 1, False),
    "stop":                           ShapeMapping("reply",     None, 1, False),
    "return_documents":               ShapeMapping("reply",     None, 1, False),
    "flow_control.for_each":          ShapeMapping("loop",      None, 2, False, notes="For Each → For Each Mule"),
    "notify":                         ShapeMapping("call",      None, 1, False, notes="Boomi Notify → Logger or Notification"),

    # ── Sub-process shapes ────────────────────────────────────────────────────
    "subprocess_call":                ShapeMapping("call",      None, 2, False, notes="Sub-process → flow-ref"),
    "process_call":                   ShapeMapping("call",      None, 2, False, notes="Process call → flow-ref"),

    # ── Scheduling ────────────────────────────────────────────────────────────
    "start.schedule":                 ShapeMapping("receive",   "timer", 1, False),
    "start.connector":                ShapeMapping("receive",   None,    1, False),

    # ── Data quality / other ──────────────────────────────────────────────────
    "business_rules":                 ShapeMapping("transform", None, 3, True,  notes="Business rules → DataWeave choice"),
    "set_properties":                 ShapeMapping("transform", None, 1, False, notes="Set properties → Set Variable"),
    "remove_properties":              ShapeMapping("transform", None, 1, False),
    "pgp_encrypt":                    ShapeMapping("transform", None, 2, True,  notes="PGP → Mule Crypto module"),
    "pgp_decrypt":                    ShapeMapping("transform", None, 2, True,  notes="PGP → Mule Crypto module"),
    "trading_partner":                ShapeMapping("call",      None, 5, True,  True, "Trading Partner — manual intervention"),

    # ── v2: canonical names from fixed parser (BUG-5,7,8,9,10 fix) ───────────
    "set_variable":                   ShapeMapping("transform", None, 1, False, notes="documentproperties → set-variable"),
    "cache_load":                     ShapeMapping("call",      None, 2, False, notes="doccacheload → os:retrieve"),
    "cache_retrieve":                 ShapeMapping("call",      None, 2, False, notes="doccacheretrieve → os:retrieve"),
    "cache_remove":                   ShapeMapping("transform", None, 1, False, notes="doccacheremove → os:remove"),
    "try_catch":                      ShapeMapping("catch",     None, 2, False, notes="catcherrors → try/error-handler"),
    "foreach":                        ShapeMapping("loop",      None, 2, False, notes="flowcontrol → foreach"),
    "flow_ref":                       ShapeMapping("call",      None, 1, False, notes="processroute → flow-ref"),
    "logger":                         ShapeMapping("transform", None, 1, False, notes="notify/message → logger"),
    "connector":                      ShapeMapping("call",      "http",2, False, notes="connectoraction → HTTP request"),
    "dataprocess":                    ShapeMapping("transform", None, 3, True,  notes="dataprocess (Groovy/split/sort) → DataWeave or foreach"),
}

def _build_connector_map_from_palette() -> Dict[str, Dict[str, Any]]:
    """Boomi shape → Maven dep via boomi_palette_mapping + connectors_mapping.json."""
    from boomi_mule_converter.services.registry_loader import (
        boomi_shape_to_mule_connector,
        load_boomi_palette_mapping,
    )

    out: Dict[str, Dict[str, Any]] = {}
    shapes = load_boomi_palette_mapping().get("shapes") or {}
    for shape_type in shapes:
        dep = boomi_shape_to_mule_connector(shape_type)
        if dep:
            out[shape_type] = dep
    return out


BOOMI_TO_MULE_CONNECTOR: Dict[str, Dict[str, Any]] = _build_connector_map_from_palette()


class BoomiShapeRegistry:
    """
    Deterministic registry: Boomi shape type → IR step + complexity info.
    Loaded from config/boomi_palette_mapping.json (falls back to builtin dict).
    """

    def __init__(self, palette_json_path: Optional[str] = None):
        self._registry: Dict[str, ShapeMapping] = dict(BUILTIN_REGISTRY)
        self._load_palette_json(palette_json_path)
        self._connector_map: Dict[str, Dict[str, Any]] = (
            _build_connector_map_from_palette()
        )

    def _load_palette_json(self, path: Optional[str] = None) -> None:
        try:
            if path and Path(path).exists():
                import json

                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            else:
                from boomi_mule_converter.services.registry_loader import load_boomi_palette_mapping

                data = load_boomi_palette_mapping()
        except FileNotFoundError:
            logger.warning("[REGISTRY] boomi_palette_mapping.json not found — builtin only")
            return

        for shape_type, entry in (data.get("shapes") or {}).items():
            self._registry[shape_type] = ShapeMapping(
                ir_step_type=entry.get("ir_step_type", "transform"),
                ir_protocol=entry.get("ir_protocol"),
                complexity_weight=int(entry.get("complexity_weight", 1)),
                requires_ai=bool(entry.get("requires_ai", False)),
                manual_flag=bool(entry.get("manual_flag", False)),
                notes=entry.get("notes", ""),
            )

    def lookup(self, shape_type: str) -> ShapeMapping:
        """Return mapping for shape_type; fallback to generic 'transform' if unknown."""
        mapping = self._registry.get(shape_type)
        if not mapping:
            # Fuzzy fallback: check if it starts with a known prefix
            for key in self._registry:
                if shape_type.startswith(key):
                    return self._registry[key]
            logger.warning(f"[REGISTRY] Unknown Boomi shape: {shape_type!r} — using fallback")
            return ShapeMapping("transform", None, 2, True, notes=f"Unknown shape: {shape_type}")
        return mapping

    def get_mule_connector(self, boomi_connector_type: str) -> Optional[Dict[str, Any]]:
        """Return Mule Maven dependency info for a Boomi connector type."""
        return self._connector_map.get(boomi_connector_type)

    def get_all_required_connectors(self, shape_types: List[str]) -> List[Dict[str, Any]]:
        """
        Given a list of Boomi shape types, return unique Mule connector dependencies.
        Base HTTP + APIKit from connectors_mapping.json.
        """
        from boomi_mule_converter.services.registry_loader import default_base_connectors

        connectors: Dict[str, Dict[str, Any]] = {}
        for dep in default_base_connectors():
            connectors[dep["artifact"]] = dep
        for shape_type in shape_types:
            dep = self.get_mule_connector(shape_type)
            if dep:
                connectors[dep["artifact"]] = dep
        return list(connectors.values())

    def score_complexity(self, shapes: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Score overall process complexity (1–10) from its shapes.
        Returns dict with overall score and breakdown.
        """
        total_weight = 0
        ai_required = 0
        manual_items = 0
        shape_count = len(shapes)

        for shape in shapes:
            shape_type = shape.get("type", "")
            mapping = self.lookup(shape_type)
            total_weight += mapping.complexity_weight
            if mapping.requires_ai:
                ai_required += 1
            if mapping.manual_flag:
                manual_items += 1

        # Complexity formula: base on shape density + AI ratio + manual items
        ai_ratio = ai_required / max(shape_count, 1)
        raw_score = (
            min(total_weight / max(shape_count, 1), 5) * 1.0   # avg weight 1–5
            + ai_ratio * 3                                       # AI ratio bonus
            + manual_items * 1.5                                 # manual items penalty
            + min(shape_count / 20, 2)                           # size bonus (caps at 2)
        )
        overall = min(10, max(1, round(raw_score)))
        requires_ai_generation = overall >= 5 or ai_required > 0

        return {
            "overall": overall,
            "shape_count": shape_count,
            "ai_required_shapes": ai_required,
            "manual_intervention_shapes": manual_items,
            "total_complexity_weight": total_weight,
            "requires_ai": requires_ai_generation,
            "requires_manual": manual_items > 0,
        }
