"""
Load JSON registries: connectors_mapping.json, boomi_palette_mapping.json.
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("boomi.mule.config")

CONNECTORS_MAPPING_FILE = "connectors_mapping.json"
BOOMI_PALETTE_MAPPING_FILE = "boomi_palette_mapping.json"
PLATFORM_SETTINGS_FILE = "platform_settings.json"

_PKG_CONFIG = Path(__file__).resolve().parent.parent / "config"
_ROOT_CONFIG = Path.cwd() / "config"


def _resolve_config_dir() -> Path:
    if (_ROOT_CONFIG / PLATFORM_SETTINGS_FILE).exists():
        return _ROOT_CONFIG
    return _PKG_CONFIG


def config_dir() -> Path:
    return _resolve_config_dir()


def _load_json(name: str) -> Dict[str, Any]:
    path = _resolve_config_dir() / name
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    with path.open(encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def load_connectors_mapping() -> Dict[str, Any]:
    return _load_json(CONNECTORS_MAPPING_FILE)


@lru_cache(maxsize=1)
def load_boomi_palette_mapping() -> Dict[str, Any]:
    return _load_json(BOOMI_PALETTE_MAPPING_FILE)


@lru_cache(maxsize=1)
def load_platform_settings() -> Dict[str, Any]:
    return _load_json(PLATFORM_SETTINGS_FILE)


@lru_cache(maxsize=1)
def connectors_by_type() -> Dict[str, Dict[str, Any]]:
    data = load_connectors_mapping()
    index: Dict[str, Dict[str, Any]] = {}
    for entry in data.get("connectors", []):
        ctype = (entry.get("connectorType") or "").upper()
        if ctype:
            index[ctype] = entry
    return index


@lru_cache(maxsize=1)
def connectors_by_artifact() -> Dict[str, Dict[str, Any]]:
    data = load_connectors_mapping()
    index: Dict[str, Dict[str, Any]] = {}
    for entry in data.get("connectors", []):
        aid = entry.get("artifactId")
        if aid:
            index[aid] = entry
    return index


def mule_runtime_version() -> str:
    return str(load_connectors_mapping().get("muleRuntimeVersion", "4.9.0"))


def maven_dependency(entry: Dict[str, Any], classifier: str = "mule-plugin") -> Dict[str, str]:
    """Normalize connector JSON entry to PomGenerator dependency dict."""
    return {
        "group": entry.get("groupId", ""),
        "artifact": entry.get("artifactId", ""),
        "version": entry.get("version", ""),
        "classifier": classifier,
    }


def boomi_shape_to_mule_connector(shape_type: str) -> Optional[Dict[str, str]]:
    """
    Resolve Boomi shape → Maven dependency via palette connector_type + connectors_mapping.json.
    """
    palette = load_boomi_palette_mapping()
    shape = (palette.get("shapes") or {}).get(shape_type)
    if not shape:
        return None
    ctype = shape.get("connector_type")
    if not ctype:
        return None
    entry = connectors_by_type().get(str(ctype).upper())
    if not entry:
        return None
    dep = maven_dependency(entry)
    return {
        "artifact": dep["artifact"],
        "version": dep["version"],
        "group": dep["group"],
    }


def default_base_connectors() -> List[Dict[str, str]]:
    """HTTP + APIKit always included (from connectors_mapping.json)."""
    by_type = connectors_by_type()
    out: List[Dict[str, str]] = []
    for ctype in ("HTTP", "APIKIT-MODULE"):
        entry = by_type.get(ctype)
        if entry:
            dep = maven_dependency(entry)
            out.append({
                "artifact": dep["artifact"],
                "version": dep["version"],
                "group": dep["group"],
            })
    return out


def munit_dependencies() -> List[Dict[str, str]]:
    by_type = connectors_by_type()
    out: List[Dict[str, str]] = []
    for ctype in ("MUNIT-RUNNER", "MUNIT-TOOLS"):
        entry = by_type.get(ctype)
        if entry:
            dep = maven_dependency(entry)
            out.append({
                "artifact": dep["artifact"],
                "version": dep["version"],
                "group": dep["group"],
            })
    return out
