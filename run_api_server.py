"""
Run FastAPI server from repo root.

Usage:
    python run_api_server.py
    uvicorn api_server.main:app --host 0.0.0.0 --port 9000 --reload
"""
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
os.chdir(root)
src = root / "src"
if str(src) not in sys.path:
    sys.path.insert(0, str(src))
if str(root) not in sys.path:
    sys.path.insert(0, str(root))

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "api_server.main:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "9000")),
        reload=True,
        log_level="info",
    )
