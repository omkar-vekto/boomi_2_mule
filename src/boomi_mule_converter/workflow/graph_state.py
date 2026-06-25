"""
Typed LangGraph state for Stage 5 migration workflow.

Uses reducers for append-only lists (artifacts, errors, trace) per LangGraph best practice.
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, Dict, List, Optional, TypedDict


def _merge_dict(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(left or {})
    out.update(right or {})
    return out


class MigrationGraphState(TypedDict, total=False):
    """Serializable state passed between graph nodes."""

    # Inputs (set at invoke)
    ir: Dict[str, Any]
    plan: Dict[str, Any]
    app_name: str
    context_options: Dict[str, Any]

    # Planner / design (deterministic)
    complexity: Dict[str, Any]
    risk_summary: Dict[str, Any]

    # Task queue (serializable specs — no callables)
    pending_tasks: List[Dict[str, Any]]
    current_task: Optional[Dict[str, Any]]
    completed_task_ids: Annotated[List[str], operator.add]

    # Current artifact QA loop
    current_artifact: Optional[Dict[str, Any]]
    validation_passed: bool
    validation_errors: List[str]
    fix_attempts: int
    max_fix_attempts: int

    # Outputs (reducers)
    artifacts: Annotated[List[Dict[str, Any]], operator.add]
    errors: Annotated[List[str], operator.add]
    warnings: Annotated[List[str], operator.add]
    trace: Annotated[List[Dict[str, Any]], operator.add]

    # Observability
    workflow_metadata: Annotated[Dict[str, Any], _merge_dict]
    status: str  # running | completed | failed


def trace_event(
    node: str,
    event: str,
    detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    import time

    return {
        "node": node,
        "event": event,
        "ts": time.time(),
        "detail": detail or {},
    }
