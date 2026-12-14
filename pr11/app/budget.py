import datetime
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

DAILY_USD = float(os.getenv("BUDGET_DAILY_USD", "1.00"))
WARN_AT = float(os.getenv("BUDGET_WARN_AT", "0.8"))
BUDGET_FILE = os.getenv("BUDGET_FILE", "state/budget.json")

log = logging.getLogger("app.budget")
_lock = threading.Lock()


class BudgetExceeded(Exception):
    def __init__(self, spent: float, limit: float, resets_at: str) -> None:
        super().__init__(f"денний ліміт витрат {limit:g} $ вичерпано (витрачено {spent:.4f} $); "
                         f"відновиться {resets_at}")
        self.spent = spent
        self.limit = limit
        self.resets_at = resets_at


def settings() -> dict:
    return {"daily_usd": DAILY_USD, "warn_at": WARN_AT, "file": BUDGET_FILE}


def _today() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def _resets_at() -> str:
    now = _today()
    midnight = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.isoformat(timespec="seconds")


def _read() -> dict:
    day = _today().date().isoformat()
    try:
        data = json.loads(Path(BUDGET_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("day") != day:
        data = {"day": day, "spent": 0.0, "calls": 0, "warned": False}
    return data


def _write(data: dict) -> None:
    path = Path(BUDGET_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    raise OSError("не вдалося записати стан бюджету")


def check(expected_cost: float | None = None) -> None:
    with _lock:
        data = _read()
    if data["spent"] + (expected_cost or 0) >= DAILY_USD:
        raise BudgetExceeded(data["spent"], DAILY_USD, _resets_at())


def record(cost: float | None) -> None:
    if not cost:
        return
    with _lock:
        data = _read()
        data["spent"] = round(data["spent"] + cost, 8)
        data["calls"] += 1
        crossed = not data["warned"] and data["spent"] >= DAILY_USD * WARN_AT
        if crossed:
            data["warned"] = True
        _write(data)
    if crossed:
        log.warning("budget.warning", extra={"spent_usd": data["spent"], "limit_usd": DAILY_USD, "warn_at": WARN_AT})
    if data["spent"] >= DAILY_USD:
        log.error("budget.exceeded", extra={"spent_usd": data["spent"], "limit_usd": DAILY_USD})


def status() -> dict:
    with _lock:
        data = _read()
    spent = data["spent"]
    return {"day": data["day"], "spent": round(spent, 6), "limit": DAILY_USD,
            "remaining": round(max(0.0, DAILY_USD - spent), 6), "calls": data["calls"],
            "warning": spent >= DAILY_USD * WARN_AT, "exceeded": spent >= DAILY_USD, "resets_at": _resets_at()}
