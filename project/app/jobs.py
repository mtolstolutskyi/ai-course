import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterator

TERMINAL = {"done", "failed", "cancelled"}


class Hub:
    def __init__(self, workers: int = 2) -> None:
        self._events: dict[str, list[dict]] = {}
        self._status: dict[str, str] = {}
        self._cancel: set[str] = set()
        self._changed = threading.Condition()
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="analysis")

    def submit(self, analysis_id: str, fn: Callable[[], None]) -> None:
        with self._changed:
            self._events.setdefault(analysis_id, [])
            self._status[analysis_id] = "queued"
        self._pool.submit(fn)

    def emit(self, analysis_id: str, event: str, data: dict, status: str | None = None) -> None:
        with self._changed:
            events = self._events.setdefault(analysis_id, [])
            events.append({"id": len(events) + 1, "event": event, "data": data})
            if status:
                self._status[analysis_id] = status
            self._changed.notify_all()

    def cancel(self, analysis_id: str) -> None:
        with self._changed:
            self._cancel.add(analysis_id)
            self._changed.notify_all()

    def is_cancelled(self, analysis_id: str) -> bool:
        with self._changed:
            return analysis_id in self._cancel

    def known(self, analysis_id: str) -> bool:
        with self._changed:
            return analysis_id in self._events

    def subscribe(self, analysis_id: str, since: int = 0, heartbeat: float = 15.0) -> Iterator[dict | None]:
        while True:
            with self._changed:
                events = self._events.get(analysis_id, [])
                pending = events[since:]
                if not pending:
                    if self._status.get(analysis_id) in TERMINAL or analysis_id not in self._events:
                        return
                    self._changed.wait(timeout=heartbeat)
                    pending = self._events.get(analysis_id, [])[since:]
            if not pending:
                yield None
                continue
            for event in pending:
                since = event["id"]
                yield event

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
