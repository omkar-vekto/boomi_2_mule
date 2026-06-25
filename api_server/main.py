"""
Dell Boomi → Mule 4 — FastAPI Backend Server

Exposes /convert, /status/{id}, /download/{id}, /health, /jobs endpoints.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse

# Repo root on path for src package + api_server
_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
for p in (_SRC, _ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

load_dotenv(_ROOT / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(name)-35s | %(levelname)-5s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("boomi.mule.server")

SERVER_API_KEY = os.getenv("SERVER_API_KEY", "").strip()


def require_api_key(authorization: Optional[str] = Header(None)) -> None:
    if not SERVER_API_KEY:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing or malformed Authorization header")
    if authorization.split(" ", 1)[1].strip() != SERVER_API_KEY:
        raise HTTPException(401, "Invalid API key")


app = FastAPI(
    title="Dell Boomi → Mule 4 Accelerator API",
    description="Dell Boomi to MuleSoft 4 migration engine",
    version="2.0.0",
)

JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
WORK_ROOT = Path(tempfile.gettempdir()) / "boomi_mule_jobs"
WORK_ROOT.mkdir(parents=True, exist_ok=True)
MAX_CONCURRENT_JOBS = int(os.getenv("MAX_CONCURRENT_JOBS", "3"))
PIPELINE_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)


def _update_job(request_id: str, **fields) -> None:
    with JOBS_LOCK:
        if request_id in JOBS:
            JOBS[request_id].update(fields)


def _run_job(request_id: str, input_zip_path: Path, project_name: str) -> None:
    job_dir = input_zip_path.parent
    output_dir = job_dir / "output"
    output_dir.mkdir(exist_ok=True)

    if not PIPELINE_SEMAPHORE.acquire(blocking=False):
        _update_job(request_id, status="queued", progress="0%", message="Waiting for pipeline slot…")
        PIPELINE_SEMAPHORE.acquire()

    try:
        _update_job(request_id, status="processing", progress="5%", message="Initialising pipeline")
        from boomi_mule_converter import BoomiMuleConverter

        converter = BoomiMuleConverter()

        def _progress_cb(phase: str, pct: int, msg: str) -> None:
            _update_job(request_id, progress=f"{pct}%", message=f"[{phase}] {msg}")

        result = converter.migrate(
            source=str(input_zip_path),
            project_name=project_name,
            output_dir=str(output_dir),
            progress_callback=_progress_cb,
        )

        if result.get("status") != "SUCCESS":
            _update_job(
                request_id,
                status="failed",
                progress="100%",
                message=f"Pipeline failed: {result.get('error', 'unknown')}",
                completed_at=datetime.utcnow().isoformat() + "Z",
                result=result,
            )
            return

        _update_job(request_id, progress="90%", message="Packaging output ZIP")
        project_root = Path(result.get("projectRoot", str(output_dir / project_name)))
        result_zip = job_dir / "result.zip"
        with zipfile.ZipFile(result_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(project_root.rglob("*")):
                if f.is_file():
                    zf.write(f, f.relative_to(project_root.parent))

        _update_job(
            request_id,
            status="completed",
            progress="100%",
            message="Migration completed successfully",
            completed_at=datetime.utcnow().isoformat() + "Z",
            result_zip=str(result_zip),
            stats=result.get("statistics", {}),
            total_files=result.get("totalFiles", 0),
            token_usage=result.get("llmStats", {}),
            model_usage=result.get("modelUsage", {}),
            phases=result.get("phases", []),
        )
    except Exception as e:
        logger.exception("Job %s crashed", request_id)
        _update_job(
            request_id,
            status="failed",
            progress="100%",
            message=f"Pipeline crashed: {e}",
            completed_at=datetime.utcnow().isoformat() + "Z",
        )
    finally:
        PIPELINE_SEMAPHORE.release()


@app.get("/")
def root() -> Dict[str, Any]:
    return {
        "service": "Dell Boomi → Mule 4 Accelerator API",
        "version": "2.0.0",
        "endpoints": ["/convert", "/status/{id}", "/download/{id}", "/jobs", "/health"],
    }


@app.get("/health")
def health() -> Dict[str, Any]:
    with JOBS_LOCK:
        running = sum(1 for j in JOBS.values() if j.get("status") == "processing")
        queued = sum(1 for j in JOBS.values() if j.get("status") == "queued")
        done = sum(1 for j in JOBS.values() if j.get("status") == "completed")
        failed = sum(1 for j in JOBS.values() if j.get("status") == "failed")
    return {
        "status": "ok",
        "max_concurrent": MAX_CONCURRENT_JOBS,
        "running": running,
        "queued": queued,
        "completed": done,
        "failed": failed,
        "slots_free": max(MAX_CONCURRENT_JOBS - running, 0),
    }


@app.post("/convert", dependencies=[Depends(require_api_key)])
async def convert(
    file: UploadFile = File(...),
    project_name: Optional[str] = Form(None),
    source_type: Optional[str] = Form("boomi"),
) -> Dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "File must be a .zip Boomi export")

    request_id = str(uuid.uuid4())
    job_dir = WORK_ROOT / request_id
    job_dir.mkdir(parents=True, exist_ok=True)
    input_zip_path = job_dir / file.filename
    contents = await file.read()
    input_zip_path.write_bytes(contents)
    derived_name = project_name or Path(file.filename).stem.replace("_", "-").lower()

    with JOBS_LOCK:
        JOBS[request_id] = {
            "request_id": request_id,
            "status": "queued",
            "progress": "0%",
            "message": "Queued for processing",
            "filename": file.filename,
            "file_size_kb": round(len(contents) / 1024, 1),
            "project_name": derived_name,
            "source_type": source_type or "boomi",
            "submitted_at": datetime.utcnow().isoformat() + "Z",
        }

    threading.Thread(
        target=_run_job,
        args=(request_id, input_zip_path, derived_name),
        daemon=True,
        name=f"boomi-mule-{request_id[:8]}",
    ).start()

    return {
        "request_id": request_id,
        "status": "queued",
        "message": "Migration queued — poll /status/{request_id}",
    }


@app.get("/status/{request_id}", dependencies=[Depends(require_api_key)])
def status(request_id: str) -> Dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS.get(request_id)
    if not job:
        raise HTTPException(404, f"Request ID {request_id} not found")
    return {k: v for k, v in job.items() if k not in ("result", "result_zip")}


@app.get("/download/{request_id}", dependencies=[Depends(require_api_key)])
def download(request_id: str):
    with JOBS_LOCK:
        job = JOBS.get(request_id)
    if not job:
        raise HTTPException(404, f"Request ID {request_id} not found")
    if job.get("status") != "completed":
        raise HTTPException(400, f"Not ready. Status: {job.get('status')}")
    result_zip = job.get("result_zip")
    if not result_zip or not Path(result_zip).exists():
        raise HTTPException(500, "Result file missing")
    download_name = f"{job.get('project_name', 'migrated')}-mule4.zip"
    return FileResponse(result_zip, media_type="application/zip", filename=download_name)


@app.delete("/jobs/{request_id}", dependencies=[Depends(require_api_key)])
def delete_job(request_id: str) -> Dict[str, str]:
    with JOBS_LOCK:
        JOBS.pop(request_id, None)
    shutil.rmtree(WORK_ROOT / request_id, ignore_errors=True)
    return {"request_id": request_id, "message": "Job deleted"}


@app.get("/jobs")
def list_jobs(limit: int = 50) -> Dict[str, Any]:
    with JOBS_LOCK:
        jobs = list(JOBS.values())[-limit:]
    return {
        "count": len(JOBS),
        "jobs": [{k: v for k, v in j.items() if k not in ("result", "result_zip")} for j in jobs],
    }
