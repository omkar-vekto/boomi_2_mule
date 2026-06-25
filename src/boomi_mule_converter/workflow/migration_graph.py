"""
Stage 5 — LangGraph StateGraph for Boomi → Mule migration develop phase.

Industry practices:
  - Typed state with reducers (graph_state.py)
  - Explicit nodes matching agent diagram (Planner/Design → Generate → Validate → Fix)
  - Conditional edges for fix retry loop (bounded)
  - Non-serializable deps via RunnableConfig「configurable」
  - Optional MemorySaver / SqliteSaver checkpointing
  - interrupt_before for human-in-the-loop before Fixer LLM
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Literal, Optional, Union

try:
    from langchain_core.runnables import RunnableConfig
except ImportError:
    RunnableConfig = Dict[str, Any]  # type: ignore[misc, assignment]

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext
from boomi_mule_converter.agents.planner_agent import PlannerAgent
from boomi_mule_converter.agents.risk_analyst_agent import RiskAnalystAgent
from boomi_mule_converter.ir.schema import IntermediateRepresentation
from boomi_mule_converter.workflow.artifact_pipeline import VALIDATABLE_TYPES
from boomi_mule_converter.workflow.graph_state import MigrationGraphState, trace_event
from boomi_mule_converter.workflow.task_executor import MigrationTaskExecutor, topological_task_order

logger = logging.getLogger("boomi.mule.graph")

try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError:
        SqliteSaver = None  # type: ignore

    _LANGGRAPH_AVAILABLE = True
except ImportError:
    _LANGGRAPH_AVAILABLE = False
    MemorySaver = None  # type: ignore
    SqliteSaver = None  # type: ignore
    StateGraph = None  # type: ignore
    END = START = None  # type: ignore


def langgraph_available() -> bool:
    return _LANGGRAPH_AVAILABLE


def _cfg(config: Optional[Union[RunnableConfig, Dict]]) -> Dict[str, Any]:
    if config is None:
        return {}
    if isinstance(config, dict):
        return config.get("configurable") or {}
    return getattr(config, "configurable", None) or {}


def _ir(state: MigrationGraphState) -> IntermediateRepresentation:
    return IntermediateRepresentation.model_validate(state["ir"])


def _artifact_from_dict(data: Optional[Dict]) -> Optional[GeneratedArtifact]:
    if not data:
        return None
    return GeneratedArtifact(**data)


def _artifact_to_dict(art: GeneratedArtifact) -> Dict[str, Any]:
    from dataclasses import asdict

    return asdict(art)


def _pick_qa_artifact(arts: List[GeneratedArtifact]) -> Optional[GeneratedArtifact]:
    for art in arts:
        if art.artifact_type in VALIDATABLE_TYPES:
            return art
    return None


# ── Nodes (deterministic except generate/fix delegate to Stage 3/4 agents) ───


def node_plan(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    ir = _ir(state)
    planner = PlannerAgent()
    plan = planner.plan(ir) if not state.get("plan") else state["plan"]
    return {
        "plan": plan,
        "complexity": plan.get("complexity", {}),
        "trace": [trace_event("plan", "completed", {"tasks": len(plan.get("task_specs", []))})],
        "workflow_metadata": {"planner": "deterministic"},
    }


def node_design(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    ir = _ir(state)
    risk = RiskAnalystAgent().analyse(ir)
    return {
        "risk_summary": risk,
        "trace": [trace_event("design", "risk_analysed", {"overall_risk": risk.get("overall_risk")})],
        "workflow_metadata": {"design": "deterministic", "llm_used": False},
    }


def node_init_queue(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    specs = state.get("plan", {}).get("task_specs") or []
    ordered = topological_task_order(specs)
    return {
        "pending_tasks": ordered,
        "current_task": None,
        "fix_attempts": 0,
        "validation_passed": True,
        "trace": [trace_event("init_queue", "ready", {"count": len(ordered)})],
    }


def node_generate(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    pending = list(state.get("pending_tasks") or [])
    if not pending:
        return {"status": "completed", "trace": [trace_event("generate", "queue_empty")]}

    task = pending[0]
    rest = pending[1:]
    cfg = _cfg(config)
    executor: MigrationTaskExecutor = cfg["executor"]
    ir = _ir(state)
    on_event: Optional[Callable] = cfg.get("on_event")

    arts, errs, warns = executor.execute(
        task,
        ir,
        state["app_name"],
        on_event=on_event,
        run_inline_validation=False,
    )
    qa_target = _pick_qa_artifact(arts)
    stored = [
        _artifact_to_dict(a)
        for a in arts
        if qa_target is None or a.artifact_id != qa_target.artifact_id
    ]

    updates: Dict[str, Any] = {
        "pending_tasks": rest,
        "current_task": task,
        "current_artifact": _artifact_to_dict(qa_target) if qa_target else None,
        "fix_attempts": 0,
        "validation_passed": qa_target is None or qa_target.artifact_type not in VALIDATABLE_TYPES,
        "validation_errors": [],
        "errors": errs,
        "warnings": warns,
        "trace": [trace_event("generate", "task_done", {"task_id": task["task_id"]})],
    }
    if stored:
        updates["artifacts"] = stored
    if not qa_target and not errs:
        updates["completed_task_ids"] = [task["task_id"]]
    return updates


def node_validate(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    cfg = _cfg(config)
    validator = cfg["executor"].validator
    art = _artifact_from_dict(state.get("current_artifact"))
    if not art:
        return {
            "validation_passed": False,
            "validation_errors": ["no artifact produced"],
            "trace": [trace_event("validate", "skipped")],
        }

    val = validator.validate(art)
    passed = val.passed
    errors = [e.message for e in val.errors]
    art_dict = _artifact_to_dict(art)
    if not passed:
        art_dict["metadata"] = {
            **art.metadata,
            "validation_errors": errors,
        }
    return {
        "current_artifact": art_dict,
        "validation_passed": passed,
        "validation_errors": errors,
        "trace": [
            trace_event(
                "validate",
                "passed" if passed else "failed",
                {"errors": errors[:5]},
            )
        ],
    }


def node_fix(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    cfg = _cfg(config)
    executor: MigrationTaskExecutor = cfg["executor"]
    fixer = executor.fixer
    art = _artifact_from_dict(state.get("current_artifact"))
    if not art or not fixer or not fixer.router:
        return {
            "fix_attempts": state.get("fix_attempts", 0) + 1,
            "trace": [trace_event("fix", "skipped_no_fixer")],
        }

    from boomi_mule_converter.agents.base_plugin import ValidationError

    verrors = [
        ValidationError(
            artifact_id=art.artifact_id,
            severity="error",
            message=m,
        )
        for m in state.get("validation_errors", [])
    ]
    result = fixer.fix(art, verrors, validator_fn=executor.validator.validate)
    attempts = state.get("fix_attempts", 0) + 1
    if result.fixed and result.fixed_content:
        art.content = result.fixed_content
        art.metadata["fixed_by_agent"] = True
        art.metadata["fix_attempts"] = result.attempts

    return {
        "current_artifact": _artifact_to_dict(art),
        "fix_attempts": attempts,
        "trace": [trace_event("fix", "attempt", {"n": attempts, "fixed": result.fixed})],
    }


def node_record(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    art_dict = state.get("current_artifact")
    task = state.get("current_task") or {}
    tid = task.get("task_id", "unknown")
    out: Dict[str, Any] = {
        "current_task": None,
        "current_artifact": None,
        "completed_task_ids": [tid],
        "trace": [trace_event("record", "artifact_stored", {"task_id": tid})],
    }
    if art_dict:
        out["artifacts"] = [art_dict]
    return out


def node_finalize(
    state: MigrationGraphState,
    config: Optional[RunnableConfig] = None,
) -> Dict[str, Any]:
    completed = state.get("completed_task_ids") or []
    total = len(state.get("plan", {}).get("task_specs") or [])
    return {
        "status": "completed",
        "workflow_metadata": {
            "tasks_completed": len(completed),
            "tasks_planned": total,
            "engine": "langgraph",
        },
        "trace": [trace_event("finalize", "done", {"completed": len(completed)})],
    }


# ── Routing ─────────────────────────────────────────────────────────────────


def route_after_generate(state: MigrationGraphState) -> Literal["validate", "advance"]:
    if state.get("current_artifact"):
        return "validate"
    return "advance"


def route_after_validate(state: MigrationGraphState) -> Literal["fix", "record"]:
    if state.get("validation_passed"):
        return "record"
    attempts = state.get("fix_attempts", 0)
    max_a = state.get("max_fix_attempts", 3)
    cfg_fixer = state.get("context_options", {}).get("has_fixer", False)
    if cfg_fixer and attempts < max_a:
        return "fix"
    return "record"


def route_after_record(state: MigrationGraphState) -> Literal["generate", "finalize"]:
    if state.get("pending_tasks"):
        return "generate"
    return "finalize"


def route_after_fix(state: MigrationGraphState) -> Literal["validate"]:
    return "validate"


# ── Graph builder ───────────────────────────────────────────────────────────


def build_migration_graph(
    *,
    checkpoint_backend: str = "memory",
    checkpoint_path: Optional[str] = None,
    interrupt_before_fix: bool = False,
):
    if not _LANGGRAPH_AVAILABLE:
        raise RuntimeError(
            "LangGraph is not installed. pip install langgraph langgraph-checkpoint"
        )

    graph = StateGraph(MigrationGraphState)

    graph.add_node("plan", node_plan)
    graph.add_node("design", node_design)
    graph.add_node("init_queue", node_init_queue)
    graph.add_node("generate", node_generate)
    graph.add_node("validate", node_validate)
    graph.add_node("fix", node_fix)
    graph.add_node("record", node_record)
    graph.add_node("finalize", node_finalize)

    graph.add_edge(START, "plan")
    graph.add_edge("plan", "design")
    graph.add_edge("design", "init_queue")
    graph.add_edge("init_queue", "generate")

    graph.add_conditional_edges(
        "generate",
        route_after_generate,
        {"validate": "validate", "advance": "record"},
    )
    graph.add_conditional_edges(
        "validate",
        route_after_validate,
        {"fix": "fix", "record": "record"},
    )
    graph.add_edge("fix", "validate")
    graph.add_conditional_edges(
        "record",
        route_after_record,
        {"generate": "generate", "finalize": "finalize"},
    )
    graph.add_edge("finalize", END)

    interrupt_nodes: List[str] = []
    if interrupt_before_fix:
        interrupt_nodes.append("fix")

    checkpointer = None
    if checkpoint_backend == "sqlite" and checkpoint_path and SqliteSaver:
        import sqlite3

        conn = sqlite3.connect(checkpoint_path, check_same_thread=False)
        checkpointer = SqliteSaver(conn)
    elif checkpoint_backend in ("memory", "sqlite") and MemorySaver:
        checkpointer = MemorySaver()

    compiled = graph.compile(
        checkpointer=checkpointer,
        interrupt_before=interrupt_nodes or None,
    )
    return compiled
