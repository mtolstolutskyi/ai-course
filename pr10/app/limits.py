import os
import threading
import time
from collections import deque

from dotenv import load_dotenv

load_dotenv()

PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", "10"))
WINDOW = 60.0

_hits: dict[str, deque] = {}
_lock = threading.Lock()


class RateLimited(Exception):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"ліміт вичерпано, повторіть через {retry_after:.0f} с")
        self.retry_after = retry_after


def settings() -> dict:
    return {"per_minute": PER_MINUTE, "window": WINDOW}


def acquire(client: str) -> None:
    now = time.monotonic()
    with _lock:
        hits = _hits.setdefault(client, deque())
        while hits and now - hits[0] >= WINDOW:
            hits.popleft()
        if len(hits) >= PER_MINUTE:
            raise RateLimited(max(1.0, WINDOW - (now - hits[0])))
        hits.append(now)
        for other in [c for c, h in _hits.items() if not h or now - h[-1] >= WINDOW]:
            del _hits[other]
