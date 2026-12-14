import json
import os
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

from .state import Run, Step

load_dotenv()

RUNS_DIR = Path(os.getenv("RUNS_DIR", "runs"))
_lock = threading.Lock()


def _path(run_id: str) -> Path:
    if not run_id.replace("-", "").isalnum():
        raise ValueError("невірний ідентифікатор звернення")
    return RUNS_DIR / f"{run_id}.json"


def save(run: Run) -> None:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    data = json.dumps(asdict(run), ensure_ascii=False, indent=1)
    with _lock:
        fd, tmp = tempfile.mkstemp(dir=RUNS_DIR, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(20):
            try:
                os.replace(tmp, _path(run.run_id))
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05 * (attempt + 1))


def _from_dict(data: dict) -> Run:
    steps = [Step(**s) for s in data.pop("steps", [])]
    return Run(steps=steps, **data)


def load(run_id: str) -> Run | None:
    try:
        path = _path(run_id)
    except ValueError:
        return None
    if not path.exists():
        return None
    return _from_dict(json.loads(path.read_text(encoding="utf-8")))


def list_runs(status: str | None = None) -> list[Run]:
    if not RUNS_DIR.exists():
        return []
    runs = [_from_dict(json.loads(p.read_text(encoding="utf-8"))) for p in RUNS_DIR.glob("*.json")]
    runs = [r for r in runs if status is None or r.status == status]
    return sorted(runs, key=lambda r: r.created_at or "", reverse=True)
