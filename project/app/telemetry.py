import contextvars
import datetime
import json
import logging
import re
import sys
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)

ALLOWED = {
    "request_id", "analysis_id", "task_id", "method", "path", "status", "duration_ms", "stage",
    "layer", "provider", "model", "attempt", "kind", "retryable", "elapsed_ms", "prompt_version",
    "schema", "context", "tokens_in", "tokens_out", "cost_usd", "cached", "origin", "tasks", "flags",
    "breaker", "retry_after", "deadline_left_ms", "similar", "fallback", "reason", "count",
    "step", "timeout_ms", "fresh", "since",
    "budget_spent", "budget_limit", "version", "mode",
}
SECRET = re.compile(r"(AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{16,}|Bearer\s+\S+)")
_STANDARD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


def mask(value):
    if isinstance(value, str):
        return SECRET.sub("***", value)
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname, "logger": record.name, "event": record.getMessage()}
        extra = {k: v for k, v in record.__dict__.items() if k not in _STANDARD and not k.startswith("_")}
        rid = extra.pop("request_id", None) or request_id_var.get()
        if rid:
            data["request_id"] = rid
        dropped = sorted(k for k in extra if k not in ALLOWED)
        data.update({k: mask(v) for k, v in extra.items() if k in ALLOWED})
        if dropped:
            data["dropped"] = dropped
        if record.exc_info and record.exc_info[0]:
            data["exc_type"] = record.exc_info[0].__name__
        return json.dumps(data, ensure_ascii=False, default=str)


def setup(log_file: Path, level: str = "INFO", console: bool = True, stdout: bool = False) -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_deadline_inbox", False):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    except OSError as exc:
        file_handler = None
        console = True
        failure = type(exc).__name__
    if file_handler is not None:
        file_handler.setFormatter(JsonFormatter())
        file_handler._deadline_inbox = True
        root.addHandler(file_handler)
    if console:
        stream = logging.StreamHandler(sys.stdout if stdout else sys.stderr)
        stream.setFormatter(JsonFormatter())
        stream._deadline_inbox = True
        root.addHandler(stream)
    if file_handler is None:
        logging.getLogger("app.telemetry").warning("log.file_unavailable", extra={"layer": "telemetry",
                                                                                  "kind": failure})
    logging.getLogger("uvicorn.access").disabled = True
    for noisy in ("httpx", "httpcore", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
