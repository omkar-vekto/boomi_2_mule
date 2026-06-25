"""
Platform settings from config/platform_settings.json + environment overrides.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Dict

from boomi_mule_converter.branding import DEFAULT_OUTPUT_ROOT, ENV_PREFIX
from boomi_mule_converter.services.registry_loader import load_platform_settings

_DEFAULT_WORKFLOW = {
    "engine": "langgraph",
    "checkpointing": True,
    "checkpoint_backend": "memory",
    "interrupt_before_fix": False,
    "max_graph_steps": 500,
    "trace_nodes": True,
}


def _env_override_workflow(wf: Dict[str, Any]) -> Dict[str, Any]:
    engine = os.getenv(f"{ENV_PREFIX}WORKFLOW_ENGINE", "").strip()
    if engine:
        wf["engine"] = engine.lower()
    for key, env_name, cast in (
        ("max_graph_steps", f"{ENV_PREFIX}MAX_GRAPH_STEPS", int),
        (
            "interrupt_before_fix",
            f"{ENV_PREFIX}INTERRUPT_BEFORE_FIX",
            lambda v: v.lower() in ("1", "true", "yes"),
        ),
    ):
        raw = os.getenv(env_name, "").strip()
        if raw:
            try:
                wf[key] = cast(raw)
            except (TypeError, ValueError):
                pass
    return wf


@lru_cache(maxsize=1)
def load_platform_config() -> Dict[str, Any]:
    data = load_platform_settings()
    wf = {**_DEFAULT_WORKFLOW, **(data.get("workflow") or {})}
    data["workflow"] = _env_override_workflow(wf)
    runtime = {**(data.get("boomi_mule") or {})}
    out = os.getenv(f"{ENV_PREFIX}OUTPUT_ROOT", "")
    if out:
        runtime["output_root"] = out
    workers = os.getenv(f"{ENV_PREFIX}MAX_PARALLEL_WORKERS", "")
    if workers:
        try:
            runtime["max_parallel_workers"] = int(workers)
        except ValueError:
            pass
    data["boomi_mule"] = runtime
    return data


def runtime_settings() -> Dict[str, Any]:
    """Output/state paths and worker limits from platform_settings.json + env."""
    return load_platform_config().get("boomi_mule", {})


def workflow_settings() -> Dict[str, Any]:
    return load_platform_config().get("workflow", _DEFAULT_WORKFLOW)
