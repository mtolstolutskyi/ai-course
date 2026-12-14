import logging
import threading
import time
from dataclasses import dataclass

from .budget import Budget
from .errors import AppError
from .models import LLMRequest, LLMResult
from .providers.base import Provider, ProviderError
from .reliability import Breaker, Deadline, backoff

log = logging.getLogger("app.gateway")
BILLABLE = {"openai"}
MIN_ATTEMPT_S = 1.0


@dataclass
class Route:
    provider: Provider
    breaker: Breaker
    origin: str


@dataclass(frozen=True)
class Policy:
    attempt_timeout_s: float = 12.0
    max_attempts: int = 2
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 4.0
    max_concurrency: int = 2
    concurrency_wait_s: float = 5.0


class Gateway:
    def __init__(self, routes: list[Route], budget: Budget, policy: Policy | None = None) -> None:
        self.routes = routes
        self.budget = budget
        self.policy = policy or Policy()
        self.slots = threading.BoundedSemaphore(self.policy.max_concurrency)

    @property
    def provider(self) -> Provider:
        return self.routes[0].provider

    def status(self) -> list[dict]:
        return [{"role": r.origin, "name": r.provider.name, "model": r.provider.model, **r.breaker.status()}
                for r in self.routes]

    def expected_cost(self, request: LLMRequest) -> float:
        chars = sum(len(m["content"]) for m in request.messages)
        return self.budget.cost({"prompt_tokens": chars // 2, "completion_tokens": request.max_tokens})

    def _acquire(self, deadline: Deadline) -> None:
        wait = min(self.policy.concurrency_wait_s, deadline.left())
        if not self.slots.acquire(timeout=wait):
            log.warning("model.busy", extra={"layer": "gateway", "elapsed_ms": round(wait * 1000)})
            raise AppError("busy", retry_after=5)

    def call(self, request: LLMRequest, deadline: Deadline, step: int = 1) -> LLMResult:
        self.budget.check(self.expected_cost(request))
        last: ProviderError | AppError | None = None
        for route in self.routes:
            if not route.breaker.allow():
                log.warning("model.skip", extra={"layer": "gateway", "provider": route.provider.name,
                                                 "model": route.provider.model, "fallback": route.origin,
                                                 "breaker": "open"})
                last = AppError("unavailable", "Сервіс моделі тимчасово недоступний, повторіть трохи згодом.",
                                retry_after=route.breaker.retry_in())
                continue
            try:
                return self._try_route(route, request, deadline, step)
            except ProviderError as exc:
                last = exc
                if exc.kind == "auth":
                    break
        if isinstance(last, AppError):
            raise last
        if last is None:
            raise AppError("unavailable")
        raise AppError(last.kind, last.message, retry_after=last.retry_after, detail=last.detail)

    def _try_route(self, route: Route, request: LLMRequest, deadline: Deadline, step: int) -> LLMResult:
        provider = route.provider
        for attempt in range(1, self.policy.max_attempts + 1):
            left = deadline.left()
            if left < MIN_ATTEMPT_S:
                raise ProviderError("timeout", "Вичерпано час на розбір.", retryable=False,
                                    detail=f"deadline left {left:.1f}s")
            deadline.spend_call()
            timeout = min(self.policy.attempt_timeout_s, left)
            meta = {"layer": "gateway", "provider": provider.name, "model": provider.model, "attempt": attempt,
                    "step": step, "fallback": route.origin, "prompt_version": request.metadata.get("prompt_version"),
                    "schema": request.schema_name, "timeout_ms": round(timeout * 1000)}
            self._acquire(deadline)
            started = time.monotonic()
            try:
                result = provider.complete(request, timeout=timeout)
                error = None
            except ProviderError as exc:
                error = exc
            finally:
                self.slots.release()
            if error is not None:
                route.breaker.failure(error.kind)
                log.warning("model.call", extra={**meta, "status": "error", "kind": error.kind,
                                                 "retryable": error.retryable, "retry_after": error.retry_after,
                                                 "elapsed_ms": round((time.monotonic() - started) * 1000)})
                if not error.retryable or attempt == self.policy.max_attempts or route.breaker.state == "open":
                    raise error
                pause = backoff(attempt, self.policy.backoff_base_s, self.policy.backoff_cap_s, error.retry_after)
                if pause + MIN_ATTEMPT_S > deadline.left():
                    log.warning("model.retry_skipped", extra={"layer": "gateway", "provider": provider.name,
                                                              "retry_after": round(pause, 2),
                                                              "deadline_left_ms": round(deadline.left() * 1000)})
                    raise error
                log.info("model.retry", extra={"layer": "gateway", "provider": provider.name, "attempt": attempt,
                                               "retry_after": round(pause, 2)})
                time.sleep(pause)
                continue
            route.breaker.success()
            usage = result.usage or {}
            cost = self.budget.cost(usage) if result.provider in BILLABLE else 0.0
            if cost:
                self.budget.record(cost)
            log.info("model.call", extra={**meta, "provider": result.provider, "model": result.model, "status": "ok",
                                          "elapsed_ms": round((time.monotonic() - started) * 1000),
                                          "tokens_in": usage.get("prompt_tokens"),
                                          "tokens_out": usage.get("completion_tokens"), "cost_usd": cost})
            origin = "fallback" if route.origin == "fallback" else ("main" if result.provider in BILLABLE
                                                                   else result.provider)
            return result.model_copy(update={"usage": {**usage, "cost_usd": cost}, "origin": origin})
        raise ProviderError("unavailable", "Сервіс моделі тимчасово недоступний.")
