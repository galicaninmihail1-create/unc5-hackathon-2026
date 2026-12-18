"""Local-only integrated HAKAI server. No npm is needed when using the packaged frontend/dist."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
run = ROOT / "run"
run.mkdir(exist_ok=True)
os.environ["AUTH_SECURE_COOKIE"] = "false"
if os.getenv("HAKAI_LIVE_AI", "").strip().lower() not in {"1", "true", "yes"}:
    os.environ["AI_DISABLED"] = "true"
    os.environ["HAKO_ENABLED"] = "false"
os.environ["DATABASE_PATH"] = str(run / "local.sqlite3")
os.environ["CORS_ORIGINS"] = os.environ.get(
    "CORS_ORIGINS",
    "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:5173,http://localhost:5173",
)
import uvicorn  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from backend.main import app  # noqa: E402

if os.getenv("HAKAI_LIVE_AI", "").strip().lower() in {"1", "true", "yes"}:
    app.state.hako_jobs.offline_dialogue = True

dist = ROOT / "frontend/dist"
if not (dist / "index.html").is_file():
    raise SystemExit("frontend/dist missing. Run npm ci and npm run build in frontend first.")
app.mount("/", StaticFiles(directory=dist, html=True), name="workspace")
if __name__ == "__main__":
    print(
        "HAKAI local: http://127.0.0.1:8000 · Ctrl+C stops the server. No external AI.", flush=True
    )
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
