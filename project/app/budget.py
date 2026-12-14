import datetime
import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from .errors import AppError

log = logging.getLogger("app.budget")


class Budget:
    def __init__(self, path: Path, daily_usd: float, price_in: float, price_out: float) -> None:
        self.path = path
        self.daily_usd = daily_usd
        self.price_in = price_in
        self.price_out = price_out
        self._lock = threading.Lock()

    def cost(self, usage: dict | None) -> float:
        usage = usage or {}
        return round((int(usage.get("prompt_tokens") or 0) * self.price_in
                      + int(usage.get("completion_tokens") or 0) * self.price_out) / 1_000_000, 8)

    def _read(self) -> dict:
        day = datetime.date.today().isoformat()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as exc:
            log.warning("budget.unreadable", extra={"layer": "budget", "kind": type(exc).__name__})
            data = {}
        return data if data.get("day") == day else {"day": day, "spent": 0.0, "calls": 0}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def check(self, expected: float = 0.0) -> None:
        with self._lock:
            data = self._read()
        if data["spent"] + expected > self.daily_usd:
            midnight = (datetime.datetime.now() + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0)
            raise AppError("budget", f"Денний ліміт витрат на модель ({self.daily_usd:g} $) вичерпано. "
                                     f"Відновиться {midnight:%d.%m о %H:%M}.",
                           retry_after=(midnight - datetime.datetime.now()).total_seconds())

    def record(self, cost: float) -> dict:
        with self._lock:
            data = self._read()
            data["spent"] = round(data["spent"] + cost, 8)
            data["calls"] += 1
            self._write(data)
        return data

    def status(self) -> dict:
        with self._lock:
            data = self._read()
        return {"day": data["day"], "spent": round(data["spent"], 6), "limit": self.daily_usd,
                "calls": data["calls"], "exceeded": data["spent"] >= self.daily_usd}
