import contextvars
import datetime
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from typing import Iterator

from . import drafting, gateway, telemetry
from .providers.base import ProviderError

TERMINAL = {'done', 'failed', 'cancelled'}

@dataclass
class Draft:
    draft_id: str
    request_id: str
    client: str
    status: str = 'queued'
    text: str = ''
    attempts: int = 0
    provider: str | None = None
    model: str | None = None
    fallback: bool = False
    error: dict | None = None
    usage: dict | None = None
    elapsed: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    created_at: str = ''
    updated_at: str = ''
    events: list[dict] = field(default_factory=list)
    cached: bool = False
    cost: float | None = None
    cost_estimated: bool = False
    fresh: bool = False
    trace_id: str | None = None
_drafts: dict[str, Draft] = {}
_order: list[str] = []
_lock = threading.Lock()
_changed = threading.Condition(_lock)

def _now() -> str:
    return datetime.datetime.now().isoformat(timespec='seconds')

def new_draft(request_id: str, client: str) -> Draft:
    draft = Draft(draft_id=uuid.uuid4().hex[:8], request_id=request_id, client=client, created_at=_now(), updated_at=_now())
    with _lock:
        _drafts[draft.draft_id] = draft
        _order.insert(0, draft.draft_id)
    return draft

def get(draft_id: str) -> Draft | None:
    with _lock:
        return _drafts.get(draft_id)

def list_drafts(limit: int=50) -> list[Draft]:
    with _lock:
        return [_drafts[i] for i in _order[:limit]]

def emit(draft: Draft, event: str, data: dict | None=None) -> None:
    with _changed:
        draft.events.append({'id': len(draft.events) + 1, 'event': event, 'data': data or {}})
        draft.updated_at = _now()
        _changed.notify_all()

def subscribe(draft_id: str, since: int=0, heartbeat: float=15.0) -> Iterator[dict | None]:
    while True:
        with _changed:
            draft = _drafts.get(draft_id)
            if draft is None:
                return
            pending = draft.events[since:]
            if not pending:
                if draft.status in TERMINAL:
                    return
                _changed.wait(timeout=heartbeat)
                pending = draft.events[since:]
        if not pending:
            yield None
            continue
        for event in pending:
            yield event
        since += len(pending)

class DraftNotFound(Exception):
    pass


class DraftFinished(Exception):
    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


MAX_KEEP = int(os.getenv("DRAFTS_KEEP", "200"))
KEEP_SECONDS = int(os.getenv("DRAFTS_KEEP_SECONDS", "3600"))
_cancel: dict[str, threading.Event] = {}
log = logging.getLogger("app.jobs")


def _cleanup() -> None:
    limit = datetime.datetime.now() - datetime.timedelta(seconds=KEEP_SECONDS)
    with _lock:
        for draft_id in list(_order):
            draft = _drafts[draft_id]
            old = datetime.datetime.fromisoformat(draft.updated_at) < limit
            if draft.status in TERMINAL and (old or len(_order) > MAX_KEEP):
                _order.remove(draft_id)
                del _drafts[draft_id]
                _cancel.pop(draft_id, None)


def _set(draft: Draft, event: str, data: dict, **fields) -> bool:
    with _changed:
        if draft.status in TERMINAL:
            return False
        if event in ("done", "error") and _cancel[draft.draft_id].is_set():
            draft.status = "cancelled"
            draft.events.append({"id": len(draft.events) + 1, "event": "cancelled", "data": {}})
        else:
            for key, value in fields.items():
                setattr(draft, key, value)
            draft.events.append({"id": len(draft.events) + 1, "event": event, "data": data})
        draft.updated_at = _now()
        _changed.notify_all()
        return True


def _ids(draft: Draft) -> dict:
    return {"draft_id": draft.draft_id, "request_id": draft.trace_id, "sample": draft.request_id, "client": draft.client}


def _run(draft: Draft, sample: dict) -> None:
    flag = _cancel[draft.draft_id]

    def on_delta(text: str) -> None:
        with _changed:
            if draft.status in TERMINAL:
                return
            draft.text += text
            draft.events.append({"id": len(draft.events) + 1, "event": "delta", "data": {"text": text}})
            _changed.notify_all()

    def on_status(info: dict) -> None:
        with _changed:
            if draft.status in TERMINAL:
                return
            draft.status = info.get("status", draft.status)
            if info.get("try"):
                draft.attempts = info["try"]
            draft.provider = info.get("provider", draft.provider)
            draft.model = info.get("model", draft.model)
            draft.fallback = info.get("fallback", draft.fallback)
            draft.cached = info.get("cached", draft.cached)
            if info.get("restart"):
                draft.text = ""
            draft.events.append({"id": len(draft.events) + 1, "event": "status", "data": info})
            draft.updated_at = _now()
            _changed.notify_all()

    try:
        request = drafting.build_request(sample)
        request.metadata.update({"draft_id": draft.draft_id, "trace_id": draft.trace_id, "client": draft.client,
                                 "fresh": draft.fresh})
        outcome = gateway.generate(request, on_delta, on_status, flag.is_set)
        result = outcome["result"]
        warnings = drafting.check(result.text, sample)
        if result.finish_reason == "length":
            warnings.insert(0, "Чернетку обрізано лімітом токенів: допишіть кінець або замовте ще раз.")
        elapsed = {k: v for k, v in outcome["elapsed"].items() if v is not None}
        data = {"text": result.text, "provider": result.provider, "model": result.model, "usage": result.usage,
                "elapsed": elapsed, "attempts": outcome["attempts"], "fallback": outcome["fallback"],
                "warnings": warnings, "path": outcome["path"], "cached": result.cached, "cost": result.cost,
                "cost_estimated": result.cost_estimated}
        _set(draft, "done", data, status="done", text=result.text, provider=result.provider, model=result.model,
             usage=result.usage, elapsed=elapsed, attempts=outcome["attempts"], fallback=outcome["fallback"],
             warnings=warnings, cached=result.cached, cost=result.cost, cost_estimated=result.cost_estimated)
        log.info("draft.done", extra={**_ids(draft), "status": draft.status, "attempts": outcome["attempts"],
                                      "provider": result.provider, "model": result.model, "cached": result.cached,
                                      "fallback": outcome["fallback"], "cost_usd": result.cost,
                                      "cost_estimated": result.cost_estimated, "chars": len(result.text),
                                      "warnings": len(warnings), "first_token_s": elapsed.get("first_token"),
                                      "duration_s": elapsed.get("total")})
    except ProviderError as error:
        path = getattr(error, "path", [])
        elapsed = {k: v for k, v in (getattr(error, "elapsed", None) or {}).items() if v is not None}
        cost = getattr(error, "cost", None)
        cost_estimated = getattr(error, "cost_estimated", False)
        if error.kind == "cancelled":
            _set(draft, "cancelled", {"text_kept": len(draft.text), "cost": cost, "cost_estimated": cost_estimated},
                 status="cancelled", elapsed=elapsed, cost=cost, cost_estimated=cost_estimated)
            log.info("draft.cancelled", extra={**_ids(draft), "attempts": getattr(error, "attempts", None),
                                               "chars_kept": len(draft.text), "cost_usd": cost,
                                               "cost_estimated": cost_estimated, "duration_s": elapsed.get("total")})
            return
        info = {"kind": error.kind, "message": error.message, "retryable": error.retryable,
                "request_id": draft.trace_id}
        if error.retry_after:
            info["retry_after"] = error.retry_after
        _set(draft, "error", {**info, "attempts": getattr(error, "attempts", None), "path": path, "cost": cost,
                              "cost_estimated": cost_estimated},
             status="failed", error=info, elapsed=elapsed, cost=cost, cost_estimated=cost_estimated)
        log.error("draft.failed", extra={**_ids(draft), "kind": error.kind, "retryable": error.retryable,
                                         "attempts": getattr(error, "attempts", None), "cost_usd": cost,
                                         "cost_estimated": cost_estimated, "duration_s": elapsed.get("total")})
    except Exception:
        log.exception("draft.crashed", extra=_ids(draft))
        info = {"kind": "unknown", "message": "Непередбачений збій застосунку. Спробуйте ще раз.", "retryable": True,
                "request_id": draft.trace_id}
        _set(draft, "error", info, status="failed", error=info)


def start(sample: dict, client: str, fresh: bool = False) -> Draft:
    _cleanup()
    draft = new_draft(sample["id"], client)
    draft.fresh = fresh
    draft.trace_id = telemetry.request_id_var.get()
    _cancel[draft.draft_id] = threading.Event()
    emit(draft, "status", {"status": "queued", "detail": "у черзі"})
    log.info("draft.created", extra={**_ids(draft), "fresh": fresh})
    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(_run, draft, sample), daemon=True, name=f"draft-{draft.draft_id}").start()
    return draft


def cancel(draft_id: str) -> Draft:
    with _lock:
        draft = _drafts.get(draft_id)
        if draft is None:
            raise DraftNotFound(draft_id)
        if draft.status in TERMINAL:
            raise DraftFinished(draft.status)
        _cancel[draft_id].set()
    return draft
