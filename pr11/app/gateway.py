import logging
import os
import queue
import random
import threading
import time
from dataclasses import replace
from typing import Callable

from dotenv import load_dotenv

from . import budget, cache, costs
from .providers.base import Provider, ProviderError, Request, Result

load_dotenv()

log = logging.getLogger("app.gateway")

PROVIDER = os.getenv("LLM_PROVIDER", "openai")
FALLBACK = os.getenv("LLM_FALLBACK", "none")

TIMEOUT = float(os.getenv("LLM_TIMEOUT", "20"))
IDLE_TIMEOUT = float(os.getenv("LLM_IDLE_TIMEOUT", "8"))
TOTAL_TIMEOUT = float(os.getenv("LLM_TOTAL_TIMEOUT", "45"))
FALLBACK_TIMEOUT = float(os.getenv("LLM_FALLBACK_TIMEOUT", "15"))
MAX_ATTEMPTS = int(os.getenv("LLM_MAX_ATTEMPTS", "3"))
BACKOFF_BASE = float(os.getenv("LLM_BACKOFF_BASE", "0.5"))
BACKOFF_MAX = float(os.getenv("LLM_BACKOFF_MAX", "8"))
MAX_CONCURRENT = int(os.getenv("LLM_MAX_CONCURRENT", "2"))

MODEL = os.getenv("LLM_MODEL")
TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.3"))
MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "600"))

POLL = 0.1

_slots = threading.BoundedSemaphore(MAX_CONCURRENT)
_busy = 0
_busy_lock = threading.Lock()


def settings() -> dict:
    return {
        "provider": PROVIDER,
        "fallback": FALLBACK,
        "model": MODEL if PROVIDER == "openai" else make_provider(PROVIDER).model,
        "timeout": TIMEOUT,
        "idle_timeout": IDLE_TIMEOUT,
        "total_timeout": TOTAL_TIMEOUT,
        "max_attempts": MAX_ATTEMPTS,
        "max_concurrent": MAX_CONCURRENT,
    }


def make_provider(name: str) -> Provider:
    if name == "mock":
        from .providers.mock import MockProvider
        return MockProvider()
    from .providers.openai_compat import OpenAICompatProvider
    model = MODEL if name == "openai" else name
    provider = OpenAICompatProvider(os.getenv("LLM_BASE_URL", ""), os.getenv("LLM_API_KEY", ""), model, TIMEOUT)
    if name != "openai":
        provider.name = f"openai:{name}"
    return provider


def backoff(attempt: int) -> float:
    return min(BACKOFF_MAX, BACKOFF_BASE * 2 ** (attempt - 1)) * random.uniform(0.5, 1.5)


class _Run:
    def __init__(self, on_delta, on_status, is_cancelled):
        self.on_delta = on_delta
        self.on_status = on_status
        self.is_cancelled = is_cancelled
        self.started = time.monotonic()
        self.first_token: float | None = None
        self.attempts = 0
        self.path: list[dict] = []
        self.cost = 0.0
        self.cost_estimated = False
        self.cost_known = True

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def check_cancel(self) -> None:
        if self.is_cancelled():
            raise ProviderError("cancelled", "Генерацію скасовано.")

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check_cancel()
            time.sleep(min(POLL, max(0.0, end - time.monotonic())))


def _acquire(run: _Run, deadline: float) -> float:
    global _busy
    began = time.monotonic()
    if not _slots.acquire(blocking=False):
        run.on_status({"status": "queued", "detail": f"чекає вільного місця: зайнято {MAX_CONCURRENT} з {MAX_CONCURRENT}"})
        while not _slots.acquire(timeout=POLL):
            run.check_cancel()
            if time.monotonic() >= deadline:
                raise ProviderError("timeout", "Не дочекалися вільного місця для звертання до моделі.",
                                    retryable=True, detail="semaphore wait exceeded total budget")
    with _busy_lock:
        _busy += 1
    return round(time.monotonic() - began, 3)


def _release() -> None:
    global _busy
    with _busy_lock:
        _busy -= 1
    _slots.release()


def _attempt(provider: Provider, request: Request, run: _Run, attempt_deadline: float,
             total_deadline: float) -> Result:
    feed: queue.Queue = queue.Queue()
    stop = threading.Event()

    def worker() -> None:
        stream = None
        try:
            stream = provider.stream(request)
            for chunk in stream:
                if stop.is_set():
                    break
                feed.put(("chunk", chunk))
            feed.put(("end", None))
        except ProviderError as error:
            feed.put(("error", error))
        except Exception as error:
            feed.put(("error", ProviderError("unknown", "Непередбачений збій провайдера.",
                                             detail=f"{type(error).__name__}: {error}")))
        finally:
            if stream is not None and hasattr(stream, "close"):
                try:
                    stream.close()
                except Exception:
                    pass

    threading.Thread(target=worker, daemon=True, name=f"provider-{provider.name}").start()
    started = time.monotonic()
    last = None
    parts: list[str] = []
    usage = None
    finish_reason = None
    try:
        while True:
            try:
                run.check_cancel()
            except ProviderError as error:
                error.partial = "".join(parts)
                raise
            now = time.monotonic()
            limits = [(attempt_deadline, "attempt"), (total_deadline, "total")]
            if last is not None:
                limits.append((last + IDLE_TIMEOUT, "idle"))
            deadline, which = min(limits)
            if now >= deadline:
                stop.set()
                messages = {"attempt": f"Модель не відповіла за {TIMEOUT:.0f} с.",
                            "idle": f"Модель замовкла більш ніж на {IDLE_TIMEOUT:.0f} с посеред відповіді.",
                            "total": f"Вичерпано час на запит ({TOTAL_TIMEOUT:.0f} с)."}
                error = ProviderError("timeout", messages[which], retryable=which != "total",
                                      detail=f"{which} timeout after {now - started:.1f}s, {len(parts)} chunks")
                error.partial = "".join(parts)
                raise error
            try:
                kind, value = feed.get(timeout=min(POLL, deadline - now))
            except queue.Empty:
                continue
            if kind == "error":
                value.detail = f"{value.detail or ''}; after {len(parts)} chunks"
                value.partial = "".join(parts)
                raise value
            if kind == "end":
                break
            last = time.monotonic()
            usage = value.usage or usage
            finish_reason = value.finish_reason or finish_reason
            if value.text:
                if run.first_token is None:
                    run.first_token = round(run.elapsed(), 3)
                parts.append(value.text)
                run.on_delta(value.text)
    finally:
        stop.set()
    text = "".join(parts)
    if not text.strip():
        raise ProviderError("unknown", "Модель повернула порожню відповідь.", retryable=True, detail="empty text")
    return Result(text=text, provider=provider.name, model=request.model or getattr(provider, "model", "") or "",
                  usage=usage, finish_reason=finish_reason, elapsed=round(time.monotonic() - started, 3))


def _ids(request: Request) -> dict:
    meta = request.metadata
    return {"request_id": meta.get("trace_id"), "draft_id": meta.get("draft_id"), "client": meta.get("client"),
            "sample": meta.get("request_id"), "prompt_version": meta.get("prompt_version")}


def _prompt_chars(request: Request) -> int:
    return sum(len(m.get("content") or "") for m in request.messages)


def _account(run: _Run, request: Request, provider: Provider, usage: dict | None, text: str) -> tuple[float | None, bool]:
    cost, estimated = costs.estimate(usage, provider=provider.name, model=getattr(provider, "model", None),
                                     text=text, prompt_chars=_prompt_chars(request) if text else None)
    if cost is None:
        run.cost_known = False
    else:
        run.cost += cost
        run.cost_estimated = run.cost_estimated or estimated
        budget.record(cost)
    return cost, estimated


def _try_provider(name: str, request: Request, run: _Run, budget_end: float, attempts: int,
                  fallback: bool) -> Result:
    provider = make_provider(name)
    model = getattr(provider, "model", None)
    ids = _ids(request)
    last: ProviderError | None = None
    for attempt in range(1, attempts + 1):
        run.check_cancel()
        if time.monotonic() >= budget_end:
            break
        try:
            budget.check()
        except budget.BudgetExceeded as exceeded:
            log.error("llm.budget_refused", extra={**ids, "spent_usd": exceeded.spent, "limit_usd": exceeded.limit})
            raise ProviderError("budget", f"Денний ліміт витрат вичерпано ({exceeded.spent:.4f} $ з {exceeded.limit:g} $). "
                                          f"Він відновиться {exceeded.resets_at[:16].replace('T', ' ')}; до того чернетку можна написати вручну.",
                                detail=str(exceeded)) from None
        run.attempts += 1
        status = {"status": "running", "attempt": attempt, "try": run.attempts, "provider": provider.name, "model": model,
                  "fallback": fallback, "detail": "запасний варіант" if fallback else ""}
        if run.first_token is not None:
            status["restart"] = True
            status["detail"] = "попередня спроба обірвалася, текст генерується спочатку"
            run.first_token = None
        queue_wait = _acquire(run, budget_end)
        began = time.monotonic()
        log.info("llm.attempt.start", extra={**ids, "attempt": attempt, "try": run.attempts, "provider": provider.name,
                                             "model": model, "fallback": fallback, "queue_wait_s": queue_wait})
        try:
            run.on_status(status)
            attempt_request = replace(request, metadata={**request.metadata, "attempt": attempt})
            result = _attempt(provider, attempt_request, run, min(began + TIMEOUT, budget_end), budget_end)
            cost, estimated = _account(run, request, provider, result.usage, result.text)
            counted = costs.tokens(result.usage) or (None, None, None)
            log.info("llm.attempt.end", extra={**ids, "attempt": attempt, "provider": provider.name,
                                               "model": result.model, "fallback": fallback, "status": "ok",
                                               "queue_wait_s": queue_wait,
                                               "first_token_s": round(run.first_token - (began - run.started), 3)
                                               if run.first_token is not None else None,
                                               "duration_s": round(time.monotonic() - began, 3),
                                               "prompt_tokens": counted[0], "completion_tokens": counted[1],
                                               "cached_tokens": counted[2], "cost_usd": cost,
                                               "cost_estimated": estimated, "finish_reason": result.finish_reason})
            run.path.append({"provider": provider.name, "attempt": attempt, "ok": True,
                             "seconds": round(time.monotonic() - began, 2)})
            return result
        except ProviderError as error:
            partial = getattr(error, "partial", "")
            cost, estimated = _account(run, request, provider, None, partial) if partial else (None, False)
            run.path.append({"provider": provider.name, "attempt": attempt, "ok": False, "kind": error.kind,
                             "seconds": round(time.monotonic() - began, 2)})
            level = logging.INFO if error.kind == "cancelled" else logging.WARNING
            log.log(level, "llm.attempt.end", extra={**ids, "attempt": attempt, "provider": provider.name, "model": model,
                                                     "fallback": fallback, "status": error.kind,
                                                     "retryable": error.retryable, "queue_wait_s": queue_wait,
                                                     "duration_s": round(time.monotonic() - began, 3),
                                                     "partial_chars": len(partial), "cost_usd": cost,
                                                     "cost_estimated": estimated, "error_detail": (error.detail or "")[:200]})
            if error.kind == "cancelled":
                raise
            last = error
        finally:
            _release()
        if not last.retryable or attempt == attempts:
            break
        pause = backoff(attempt)
        if last.retry_after:
            pause = max(pause, last.retry_after)
        if time.monotonic() + pause >= budget_end:
            log.warning("llm.retry_skipped", extra={**ids, "pause_s": round(pause, 2), "reason": "budget_time"})
            run.path.append({"pause": round(pause, 2), "skipped": "не вміщується в бюджет"})
            last = ProviderError(last.kind, f"{last.message} Повтор не вміщується в час на запит.",
                                 retryable=True, retry_after=last.retry_after, detail=last.detail)
            break
        log.warning("llm.retry", extra={**ids, "attempt": attempt + 1, "pause_s": round(pause, 2), "after": last.kind})
        run.path.append({"pause": round(pause, 2)})
        run.on_status({"status": "running", "attempt": attempt, "provider": provider.name, "model": model,
                       "fallback": fallback, "detail": f"{last.message} Спроба {attempt + 1} через {pause:.1f} с"})
        run.sleep(pause)
    raise last or ProviderError("timeout", f"Вичерпано час на запит ({TOTAL_TIMEOUT:.0f} с).", retryable=True)


def _summary(run: _Run, ids: dict, level: int, status: str, **fields) -> None:
    log.log(level, "llm.request", extra={**ids, "status": status, "attempts": run.attempts,
                                         "cost_usd": round(run.cost, 8) if run.cost_known or run.cost else None,
                                         "cost_estimated": run.cost_estimated, "first_token_s": run.first_token,
                                         "duration_s": round(run.elapsed(), 3), **fields})


def generate(request: Request, on_delta: Callable[[str], None],
             on_status: Callable[[dict], None], is_cancelled: Callable[[], bool]) -> dict:
    run = _Run(on_delta, on_status, is_cancelled)
    request = replace(request, max_tokens=request.max_tokens or MAX_TOKENS)
    ids = _ids(request)
    key = cache.make_key(request, request.metadata.get("prompt_version", ""), PROVIDER,
                         MODEL if PROVIDER == "openai" else PROVIDER)
    fresh = bool(request.metadata.get("fresh"))
    leader = True
    if fresh:
        cache.bypass()
        log.info("llm.cache", extra={**ids, "cache": "bypass", "key": key[:16]})
    else:
        hit = cache.get(key)
        if hit is None:
            leader = cache.lead(key)
            if not leader:
                hit = cache.get(key)
                log.info("llm.cache", extra={**ids, "cache": "joined", "hit": hit is not None, "key": key[:16]})
        if hit is not None:
            on_status({"status": "running", "provider": hit.provider, "model": hit.model, "cached": True,
                       "fallback": False, "detail": "з кешу, без звертання до моделі"})
            on_delta(hit.text)
            run.first_token = round(run.elapsed(), 3)
            _summary(run, ids, logging.INFO, "ok", cached=True, provider=hit.provider, model=hit.model, key=key[:16])
            return {"result": hit, "attempts": 0, "fallback": False, "path": [{"cache": "hit"}],
                    "elapsed": {"first_token": run.first_token, "total": round(run.elapsed(), 3)}}
        log.info("llm.cache", extra={**ids, "cache": "miss", "key": key[:16]})
    fallback = False
    try:
        try:
            try:
                result = _try_provider(PROVIDER, request, run, run.started + TOTAL_TIMEOUT, MAX_ATTEMPTS, False)
            except ProviderError as error:
                if error.kind in ("cancelled", "budget") or FALLBACK in ("none", PROVIDER):
                    raise
                log.warning("llm.fallback", extra={**ids, "from": PROVIDER, "to": FALLBACK, "reason": error.kind})
                run.path.append({"fallback": FALLBACK, "reason": error.kind})
                fallback = True
                result = _try_provider(FALLBACK, request, run, time.monotonic() + FALLBACK_TIMEOUT, 1, True)
        except ProviderError as error:
            error.path = run.path
            error.attempts = run.attempts
            error.elapsed = {"first_token": run.first_token, "total": round(run.elapsed(), 3)}
            error.cost = round(run.cost, 8) if run.cost_known or run.cost else None
            error.cost_estimated = run.cost_estimated
            level = logging.INFO if error.kind == "cancelled" else logging.ERROR
            _summary(run, ids, level, error.kind, cached=False, fallback=fallback, key=key[:16])
            raise
        if not fallback and result.finish_reason in (None, "stop"):
            cache.put(key, result)
    finally:
        if leader and not fresh:
            cache.release(key)
    result.cost = round(run.cost, 8) if run.cost_known or run.cost else None
    result.cost_estimated = run.cost_estimated
    _summary(run, ids, logging.WARNING if fallback else logging.INFO, "ok", cached=False, fallback=fallback,
             provider=result.provider, model=result.model, key=key[:16])
    return {"result": result, "attempts": run.attempts, "fallback": fallback, "path": run.path,
            "elapsed": {"first_token": run.first_token, "total": round(run.elapsed(), 3)}}
