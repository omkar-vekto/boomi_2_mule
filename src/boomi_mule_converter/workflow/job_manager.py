"""
Dell Boomi → Mule 4 — Job Manager
Manages migration/generation jobs: create, persist, resume, track.
Inspired by X→M workflow executor state management + IIB phase discipline.
"""
from __future__ import annotations
import uuid
import json
import time
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional


class JobStatus(str, Enum):
    QUEUED     = "queued"
    RUNNING    = "running"
    PAUSED     = "paused"
    COMPLETED  = "completed"
    FAILED     = "failed"
    CANCELLED  = "cancelled"


class PhaseStatus(str, Enum):
    PENDING   = "pending"
    RUNNING   = "running"
    COMPLETED = "completed"
    FAILED    = "failed"
    SKIPPED   = "skipped"


@dataclass
class PhaseRecord:
    phase:       str
    status:      PhaseStatus = PhaseStatus.PENDING
    started_at:  Optional[float] = None
    finished_at: Optional[float] = None
    artifact_paths: List[str] = field(default_factory=list)
    errors:      List[str] = field(default_factory=list)
    metrics:     Dict[str, Any] = field(default_factory=dict)

    def start(self):
        self.status = PhaseStatus.RUNNING
        self.started_at = time.time()

    def complete(self, artifacts: List[str] = None):
        self.status = PhaseStatus.COMPLETED
        self.finished_at = time.time()
        if artifacts:
            self.artifact_paths.extend(artifacts)

    def fail(self, error: str):
        self.status = PhaseStatus.FAILED
        self.finished_at = time.time()
        self.errors.append(error)

    def duration_seconds(self) -> Optional[float]:
        if self.started_at and self.finished_at:
            return round(self.finished_at - self.started_at, 2)
        return None


@dataclass
class Job:
    job_id:       str = field(default_factory=lambda: str(uuid.uuid4()))
    name:         str = "boomi-mule-job"
    mode:         str = "brownfield"        # brownfield | greenfield | hybrid
    source_type:  Optional[str] = None
    target_runtime: str = "mulesoft"
    status:       JobStatus = JobStatus.QUEUED
    created_at:   float = field(default_factory=time.time)
    updated_at:   float = field(default_factory=time.time)
    ir_path:      Optional[str] = None      # path to the IR JSON file
    output_path:  Optional[str] = None      # path to the output project
    phases:       Dict[str, PhaseRecord] = field(default_factory=dict)
    options:      Dict[str, Any] = field(default_factory=dict)
    audit_log:    List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self):
        # Initialise all seven phases
        for ph in ["analysis", "design", "mapping", "contract", "develop", "test", "deploy"]:
            if ph not in self.phases:
                self.phases[ph] = PhaseRecord(phase=ph)

    def log(self, agent: str, action: str, details: Dict[str, Any] = None):
        self.audit_log.append({
            "timestamp": time.time(),
            "agent": agent,
            "action": action,
            "details": details or {}
        })
        self.updated_at = time.time()

    def current_phase(self) -> Optional[str]:
        for ph_name, ph_rec in self.phases.items():
            if ph_rec.status == PhaseStatus.RUNNING:
                return ph_name
        return None

    def next_pending_phase(self) -> Optional[str]:
        for ph_name, ph_rec in self.phases.items():
            if ph_rec.status == PhaseStatus.PENDING:
                return ph_name
        return None

    def is_complete(self) -> bool:
        return all(
            r.status in (PhaseStatus.COMPLETED, PhaseStatus.SKIPPED)
            for r in self.phases.values()
        )

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        for ph, rec in d["phases"].items():
            rec["status"] = self.phases[ph].status.value
        return d

    def save(self, state_dir: Path):
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / f"{self.job_id}.json"
        path.write_text(json.dumps(self.to_dict(), indent=2))

    @classmethod
    def load(cls, job_id: str, state_dir: Path) -> "Job":
        path = state_dir / f"{job_id}.json"
        d = json.loads(path.read_text())
        phases = {}
        for ph_name, ph_data in d.pop("phases", {}).items():
            ph_data["status"] = PhaseStatus(ph_data["status"])
            phases[ph_name] = PhaseRecord(**ph_data)
        d["status"] = JobStatus(d["status"])
        d["phases"] = phases
        return cls(**d)


class JobManager:
    """Creates, persists, and retrieves jobs from the state store."""

    def __init__(self, state_dir: Path = Path(".boomi_mule_state")):
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def create(self, name: str, mode: str = "brownfield",
               target_runtime: str = "mulesoft",
               source_type: str = None,
               options: Dict[str, Any] = None) -> Job:
        job = Job(
            name=name,
            mode=mode,
            target_runtime=target_runtime,
            source_type=source_type,
            options=options or {}
        )
        job.save(self.state_dir)
        return job

    def get(self, job_id: str) -> Job:
        return Job.load(job_id, self.state_dir)

    def save(self, job: Job):
        job.save(self.state_dir)

    def list_jobs(self) -> List[Dict[str, Any]]:
        jobs = []
        for p in self.state_dir.glob("*.json"):
            try:
                d = json.loads(p.read_text())
                jobs.append({
                    "job_id": d["job_id"],
                    "name": d["name"],
                    "status": d["status"],
                    "created_at": d["created_at"],
                    "mode": d["mode"],
                })
            except Exception:
                pass
        return sorted(jobs, key=lambda x: x["created_at"], reverse=True)
