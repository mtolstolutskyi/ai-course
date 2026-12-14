import datetime
import logging
import random
import threading
import time
from collections import deque

from .errors import AppError

log = logging.getLogger("app.reliability")

COUNTED = {"timeout", "unavailable", "rate_limit"}


class Deadline:
    def __init__(self, total_s: float, max_calls: int) -> None:
        self.total_s = total_s
        self.end = time.monotonic() + total_s
        self.max_calls = max_calls
        self.calls = 0

    def left(self) -> float:
        return max(0.0, self.end - time.monotonic())

    def spend_call(self) -> None:
        if self.calls >= self.max_calls:
            raise AppError("timeout", "Вичерпано кількість звертань до моделі на один розбір.",
                           detail=f"calls={self.calls}")
        self.calls += 1


def backoff(attempt: int, base: float, cap: float, retry_after: float | None = None) -> float:
    pause = min(cap, base * 2 ** (attempt - 1)) * random.uniform(0.5, 1.5)
    return max(pause, retry_after or 0.0)


class Breaker:
    def __init__(self, name: str, threshold: int, window_s: float, cooldown_s: float) -> None:
        self.name = name
        self.threshold = threshold
        self.window_s = window_s
        self.cooldown_s = cooldown_s
        self.failures: deque[float] = deque()
        self.state = "closed"
        self.since = time.time()
        self.opened_at = 0.0
        self.probe = False
        self.lock = threading.Lock()

    def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.since = time.time()
            level = logging.WARNING if state in ("open", "closed") else logging.INFO
            log.log(level, "breaker.change", extra={"layer": "breaker", "provider": self.name, "breaker": state,
                                                     "count": len(self.failures)})

    def allow(self) -> bool:
        with self.lock:
            if self.state == "closed":
                return True
            if self.state == "open" and time.monotonic() - self.opened_at >= self.cooldown_s:
                self._set("half_open")
                self.probe = False
            if self.state == "half_open" and not self.probe:
                self.probe = True
                return True
            return False

    def retry_in(self) -> float:
        return max(1.0, self.cooldown_s - (time.monotonic() - self.opened_at))

    def success(self) -> None:
        with self.lock:
            self.failures.clear()
            self.probe = False
            self._set("closed")

    def failure(self, kind: str) -> None:
        with self.lock:
            if kind not in COUNTED:
                self.probe = False
                return
            now = time.monotonic()
            self.failures.append(now)
            while self.failures and now - self.failures[0] > self.window_s:
                self.failures.popleft()
            if self.state == "half_open" or len(self.failures) >= self.threshold:
                self.opened_at = now
                self.probe = False
                self._set("open")

    def status(self) -> dict:
        with self.lock:
            if self.state == "open" and time.monotonic() - self.opened_at >= self.cooldown_s:
                state = "half_open"
            else:
                state = self.state
            return {"breaker": state, "since": datetime.datetime.fromtimestamp(self.since, datetime.timezone.utc)
                    .isoformat(timespec="seconds"), "recent_failures": len(self.failures)}


class UserLimiter:
    def __init__(self, per_minute: int, window_s: float = 60.0) -> None:
        self.per_minute = per_minute
        self.window_s = window_s
        self.hits: dict[str, deque] = {}
        self.lock = threading.Lock()

    def check(self, owner: str) -> None:
        if self.per_minute <= 0:
            return
        now = time.monotonic()
        with self.lock:
            hits = self.hits.setdefault(owner, deque())
            while hits and now - hits[0] >= self.window_s:
                hits.popleft()
            if len(hits) >= self.per_minute:
                wait = max(1.0, self.window_s - (now - hits[0]))
                log.warning("limit.user", extra={"layer": "limits", "retry_after": round(wait)})
                raise AppError("user_limit", retry_after=wait)
            hits.append(now)
