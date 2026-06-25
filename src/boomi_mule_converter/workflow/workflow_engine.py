"""
Dell Boomi → Mule 4 — Workflow Engine
DAG-based task execution with parallel workers.
Inspired by X→M parallel_workflow.py and graph_builder.py.
"""
from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set
import logging
from boomi_mule_converter.branding import LOG_ROOT

logger = logging.getLogger(LOG_ROOT)


class TaskStatus(str, Enum):
    PENDING    = "pending"
    READY      = "ready"
    RUNNING    = "running"
    COMPLETED  = "completed"
    FAILED     = "failed"
    SKIPPED    = "skipped"


@dataclass
class Task:
    task_id:      str
    name:         str
    fn:           Callable
    dependencies: List[str] = field(default_factory=list)
    status:       TaskStatus = TaskStatus.PENDING
    result:       Optional[Any] = None
    error:        Optional[str] = None
    started_at:   Optional[float] = None
    finished_at:  Optional[float] = None
    metadata:     Dict[str, Any] = field(default_factory=dict)

    def is_ready(self, completed_ids: Set[str]) -> bool:
        return (self.status == TaskStatus.PENDING and
                all(d in completed_ids for d in self.dependencies))

    def duration(self) -> Optional[float]:
        if self.started_at and self.finished_at:
            return round(self.finished_at - self.started_at, 3)
        return None


class WorkflowEngine:
    """
    Executes a DAG of tasks with configurable parallelism.
    Guarantees: tasks run only after all dependencies complete.
    Failed tasks propagate failure to dependents (skip them).
    """

    def __init__(self, max_workers: int = 4):
        self.max_workers = max_workers

    def build_dag(self, task_specs: List[Dict[str, Any]]) -> Dict[str, Task]:
        """Build task graph from list of task spec dicts."""
        tasks = {}
        for spec in task_specs:
            t = Task(
                task_id=spec["task_id"],
                name=spec["name"],
                fn=spec["fn"],
                dependencies=spec.get("dependencies", []),
                metadata=spec.get("metadata", {})
            )
            tasks[t.task_id] = t
        return tasks

    async def execute(self, tasks: Dict[str, Task],
                      context: Dict[str, Any] = None,
                      on_task_complete: Callable = None) -> Dict[str, Task]:
        """Execute the DAG asynchronously, respecting dependencies."""
        ctx = context or {}
        completed_ids: Set[str] = set()
        failed_ids:    Set[str] = set()
        semaphore = asyncio.Semaphore(self.max_workers)

        async def run_task(task: Task):
            async with semaphore:
                # Skip if any dependency failed
                if any(d in failed_ids for d in task.dependencies):
                    task.status = TaskStatus.SKIPPED
                    logger.warning(f"[SKIP] {task.name} (dependency failed)")
                    return

                task.status = TaskStatus.RUNNING
                task.started_at = time.time()
                logger.info(f"[START] {task.name}")
                try:
                    if asyncio.iscoroutinefunction(task.fn):
                        task.result = await task.fn(ctx)
                    else:
                        task.result = await asyncio.get_event_loop().run_in_executor(
                            None, lambda: task.fn(ctx)
                        )
                    task.status = TaskStatus.COMPLETED
                    completed_ids.add(task.task_id)
                    logger.info("[DONE] %s (%.3fs)", task.name, task.duration() or 0)
                    if on_task_complete:
                        await on_task_complete(task)
                except Exception as e:
                    task.status = TaskStatus.FAILED
                    task.error = str(e)
                    failed_ids.add(task.task_id)
                    logger.error(f"[FAIL] {task.name}: {e}")
                finally:
                    task.finished_at = time.time()

        # Topological execution loop
        pending = set(tasks.keys())
        while pending:
            ready = [
                t for tid, t in tasks.items()
                if tid in pending and t.is_ready(completed_ids)
            ]
            if not ready:
                # Check for unresolvable state (cycles or all failed)
                still_pending = [t for tid, t in tasks.items() if tid in pending
                                 and t.status == TaskStatus.PENDING]
                if still_pending:
                    for t in still_pending:
                        t.status = TaskStatus.SKIPPED
                        t.error = "Dependency cycle or all dependencies failed"
                break

            await asyncio.gather(*[run_task(t) for t in ready])
            for t in ready:
                pending.discard(t.task_id)

        return tasks

    def execute_sync(self, tasks: Dict[str, Task], context: Dict[str, Any] = None) -> Dict[str, Task]:
        """Synchronous wrapper for the async executor."""
        return asyncio.run(self.execute(tasks, context))

    def summary(self, tasks: Dict[str, Task]) -> Dict[str, Any]:
        total     = len(tasks)
        completed = sum(1 for t in tasks.values() if t.status == TaskStatus.COMPLETED)
        failed    = sum(1 for t in tasks.values() if t.status == TaskStatus.FAILED)
        skipped   = sum(1 for t in tasks.values() if t.status == TaskStatus.SKIPPED)
        return {
            "total": total, "completed": completed,
            "failed": failed, "skipped": skipped,
            "success_rate": round(completed / total * 100, 1) if total else 0,
            "failed_tasks": [t.name for t in tasks.values() if t.status == TaskStatus.FAILED],
        }
