import logging
import os
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
NAME = "extract"
OWNER = "eval"
_service = None


def setup() -> dict:
    global _service
    sys.path.insert(0, str(PROJECT))
    os.environ.setdefault("ACCESS_TOKENS", "eval:eval-token-0000")
    os.environ["CACHE_TTL_S"] = "0"
    os.environ["DEGRADED_RULES"] = "0"
    os.environ["LLM_FALLBACK_MODELS"] = ""
    tokens = os.environ["ACCESS_TOKENS"]
    if "eval:" not in tokens:
        os.environ["ACCESS_TOKENS"] = tokens + ",eval:eval-token-0000"
    from app import settings as config
    from app import telemetry
    from app.service import Service
    settings = config.reset()
    telemetry.setup(settings.log_file, console=False)
    logging.getLogger().setLevel(logging.INFO)
    _service = Service(settings)
    return {"provider": settings.llm_provider, "model": _service.provider.model,
            "prompt_version": settings.prompt_version, "record_mode": settings.record_mode}


_restore: list = []


def before_case(case: dict) -> None:
    fixture = case.get("fixture") or {}
    if "subject_name" in fixture:
        subject = case["input"]["subject"]
        names = {s["id"]: s["name"] for s in _service.store.subjects(OWNER)}
        _restore.append((subject, names[subject]))
        _service.store._exec("UPDATE subjects SET name = ? WHERE owner = ? AND id = ?",
                             (fixture["subject_name"], OWNER, subject))


def after_case(case: dict) -> None:
    while _restore:
        subject, name = _restore.pop()
        _service.store._exec("UPDATE subjects SET name = ? WHERE owner = ? AND id = ?", (name, OWNER, subject))


def run(case: dict) -> dict:
    from app.errors import AppError
    from app.models import AnalyzeIn
    from app.telemetry import request_id_var
    request_id_var.set(f"eval-{case['id']}")
    started = time.perf_counter()
    spent_before = _service.budget.status()["spent"]
    try:
        payload = AnalyzeIn(**case["input"])
        extraction, origin = _service.process(OWNER, payload, f"eval-{case['id']}")
    except AppError as exc:
        return {"status": "error", "error": {"kind": exc.kind, "message": exc.message},
                "elapsed": round(time.perf_counter() - started, 3)}
    import json
    result = extraction.model_dump(mode="json")
    return {"status": "ok", "result": result, "text": json.dumps(result, ensure_ascii=False), "origin": origin,
            "cost": round(_service.budget.status()["spent"] - spent_before, 8),
            "elapsed": round(time.perf_counter() - started, 3)}
