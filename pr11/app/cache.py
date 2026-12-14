import hashlib
import json
import os
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

from .providers.base import Request, Result

load_dotenv()

ENABLED = os.getenv("CACHE_ENABLED", "1") == "1"
TTL_SECONDS = float(os.getenv("CACHE_TTL_SECONDS", "3600"))
MAX_ENTRIES = int(os.getenv("CACHE_MAX_ENTRIES", "500"))
CACHE_FILE = os.getenv("CACHE_FILE", "state/cache.json")
WAIT_INFLIGHT = float(os.getenv("CACHE_WAIT_INFLIGHT", "30"))

_lock = threading.Lock()
_entries: dict[str, dict] = {}
_inflight: dict[str, threading.Event] = {}
_stats = {"hits": 0, "misses": 0, "bypassed": 0, "joined": 0, "stored": 0}


def settings() -> dict:
    return {"enabled": ENABLED, "ttl_seconds": TTL_SECONDS, "max_entries": MAX_ENTRIES, "file": CACHE_FILE or None}


def _load() -> None:
    if not CACHE_FILE or not Path(CACHE_FILE).exists():
        return
    try:
        data = json.loads(Path(CACHE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    now = time.time()
    _entries.update({k: v for k, v in data.items() if v.get("expires", 0) > now})


def _save() -> None:
    if not CACHE_FILE:
        return
    path = Path(CACHE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(_entries, f, ensure_ascii=False)
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    os.remove(tmp)


def make_key(request: Request, prompt_version: str, provider: str = "", model: str | None = None) -> str:
    canonical = json.dumps({"provider": provider, "model": model or request.model, "prompt_version": prompt_version,
                            "messages": request.messages, "temperature": request.temperature,
                            "max_tokens": request.max_tokens}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get(key: str) -> Result | None:
    if not ENABLED:
        return None
    with _lock:
        entry = _entries.get(key)
        if entry and entry["expires"] > time.time():
            _stats["hits"] += 1
            return Result(**{**entry["result"], "cached": True, "cost": 0.0, "cost_estimated": False})
        if entry:
            del _entries[key]
        _stats["misses"] += 1
        return None


def bypass() -> None:
    with _lock:
        _stats["bypassed"] += 1


def lead(key: str) -> bool:
    if not ENABLED:
        return True
    with _lock:
        event = _inflight.get(key)
        if event is None:
            _inflight[key] = threading.Event()
            return True
        _stats["joined"] += 1
    event.wait(WAIT_INFLIGHT)
    return False


def release(key: str) -> None:
    with _lock:
        event = _inflight.pop(key, None)
    if event:
        event.set()


def put(key: str, result: Result) -> None:
    if not ENABLED:
        return
    with _lock:
        stored = {k: v for k, v in asdict(result).items() if k not in ("cached", "cost", "cost_estimated")}
        _entries[key] = {"result": stored, "expires": time.time() + TTL_SECONDS, "stored_at": time.time()}
        _stats["stored"] += 1
        now = time.time()
        for k in [k for k, v in _entries.items() if v["expires"] <= now]:
            del _entries[k]
        while len(_entries) > MAX_ENTRIES:
            del _entries[min(_entries, key=lambda k: _entries[k]["stored_at"])]
        _save()


def stats() -> dict:
    with _lock:
        return {**_stats, "entries": len(_entries), "enabled": ENABLED}


_load()
