import logging
import os
import queue
import random
import threading
import time
from dataclasses import replace
from typing import Callable

from dotenv import load_dotenv

from .providers.base import Provider, ProviderError, Request, Result

load_dotenv()

log = logging.getLogger("gateway")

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


def _acquire(run: _Run, deadline: float) -> None:
    global _busy
    if not _slots.acquire(blocking=False):
        run.on_status({"status": "queued", "detail": f"чекає вільного місця: зайнято {MAX_CONCURRENT} з {MAX_CONCURRENT}"})
        while not _slots.acquire(timeout=POLL):
            run.check_cancel()
            if time.monotonic() >= deadline:
                raise ProviderError("timeout", "Не дочекалися вільного місця для звертання до моделі.",
                                    retryable=True, detail="semaphore wait exceeded total budget")
    with _busy_lock:
        _busy += 1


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
            run.check_cancel()
            now = time.monotonic()
            limits = [(attempt_deadline, "attempt"), (total_deadline, "total")]
            if last is not None:
                limits.append((last + IDLE_TIMEOUT, "idle"))
            deadline, which = min(limits)
            if now >= deadline:
                messages = {"attempt": f"Модель не відповіла за {TIMEOUT:.0f} с.",
                            "idle": f"Модель замовкла більш ніж на {IDLE_TIMEOUT:.0f} с посеред відповіді.",
                            "total": f"Вичерпано час на запит ({TOTAL_TIMEOUT:.0f} с)."}
                raise ProviderError("timeout", messages[which], retryable=which != "total",
                                    detail=f"{which} timeout after {now - started:.1f}s, {len(parts)} chunks")
            try:
                kind, value = feed.get(timeout=min(POLL, deadline - now))
            except queue.Empty:
                continue
            if kind == "error":
                value.detail = f"{value.detail or ''}; after {len(parts)} chunks"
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


def _try_provider(name: str, request: Request, run: _Run, budget_end: float, attempts: int,
                  fallback: bool) -> Result:
    provider = make_provider(name)
    model = getattr(provider, "model", None)
    last: ProviderError | None = None
    for attempt in range(1, attempts + 1):
        run.check_cancel()
        if time.monotonic() >= budget_end:
            break
        run.attempts += 1
        status = {"status": "running", "attempt": attempt, "try": run.attempts, "provider": provider.name, "model": model,
                  "fallback": fallback, "detail": "запасний варіант" if fallback else ""}
        if run.first_token is not None:
            status["restart"] = True
            status["detail"] = "попередня спроба обірвалася, текст генерується спочатку"
            run.first_token = None
        _acquire(run, budget_end)
        began = time.monotonic()
        try:
            run.on_status(status)
            attempt_request = replace(request, metadata={**request.metadata, "attempt": attempt})
            result = _attempt(provider, attempt_request, run, min(began + TIMEOUT, budget_end), budget_end)
            run.path.append({"provider": provider.name, "attempt": attempt, "ok": True,
                             "seconds": round(time.monotonic() - began, 2)})
            return result
        except ProviderError as error:
            run.path.append({"provider": provider.name, "attempt": attempt, "ok": False, "kind": error.kind,
                             "seconds": round(time.monotonic() - began, 2)})
            log.warning("attempt %s/%s %s failed: %s (%s)", attempt, attempts, provider.name, error.kind, error.detail)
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
            log.warning("pause %.1fs does not fit the budget, giving up", pause)
            run.path.append({"pause": round(pause, 2), "skipped": "не вміщується в бюджет"})
            last = ProviderError(last.kind, f"{last.message} Повтор не вміщується в час на запит.",
                                 retryable=True, retry_after=last.retry_after, detail=last.detail)
            break
        run.path.append({"pause": round(pause, 2)})
        run.on_status({"status": "running", "attempt": attempt, "provider": provider.name, "model": model,
                       "fallback": fallback, "detail": f"{last.message} Спроба {attempt + 1} через {pause:.1f} с"})
        run.sleep(pause)
    raise last or ProviderError("timeout", f"Вичерпано час на запит ({TOTAL_TIMEOUT:.0f} с).", retryable=True)


def generate(request: Request, on_delta: Callable[[str], None],
             on_status: Callable[[dict], None], is_cancelled: Callable[[], bool]) -> dict:
    run = _Run(on_delta, on_status, is_cancelled)
    request = replace(request, max_tokens=request.max_tokens or MAX_TOKENS)
    fallback = False
    try:
        try:
            result = _try_provider(PROVIDER, request, run, run.started + TOTAL_TIMEOUT, MAX_ATTEMPTS, False)
        except ProviderError as error:
            if error.kind == "cancelled" or FALLBACK == "none" or FALLBACK == PROVIDER:
                raise
            log.warning("primary %s failed (%s), switching to fallback %s", PROVIDER, error.kind, FALLBACK)
            run.path.append({"fallback": FALLBACK, "reason": error.kind})
            fallback = True
            result = _try_provider(FALLBACK, request, run, time.monotonic() + FALLBACK_TIMEOUT, 1, True)
    except ProviderError as error:
        error.path = run.path
        error.attempts = run.attempts
        error.elapsed = {"first_token": run.first_token, "total": round(run.elapsed(), 3)}
        raise
    return {"result": result, "attempts": run.attempts, "fallback": fallback, "path": run.path,
            "elapsed": {"first_token": run.first_token, "total": round(run.elapsed(), 3)}}
