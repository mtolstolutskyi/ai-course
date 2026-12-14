import logging
import time

from .budget import Budget
from .errors import AppError
from .models import LLMRequest, LLMResult
from .providers.base import Provider, ProviderError
from .telemetry import mask

log = logging.getLogger("app.gateway")
BILLABLE = {"openai"}


class Gateway:
    def __init__(self, provider: Provider, budget: Budget) -> None:
        self.provider = provider
        self.budget = budget

    def expected_cost(self, request: LLMRequest) -> float:
        chars = sum(len(m["content"]) for m in request.messages)
        return self.budget.cost({"prompt_tokens": chars // 2, "completion_tokens": request.max_tokens})

    def call(self, request: LLMRequest, attempt: int = 1) -> LLMResult:
        self.budget.check(self.expected_cost(request))
        started = time.monotonic()
        meta = {"layer": "gateway", "provider": self.provider.name, "model": self.provider.model,
                "attempt": attempt, "prompt_version": request.metadata.get("prompt_version"),
                "schema": request.schema_name}
        try:
            result = self.provider.complete(request)
        except ProviderError as exc:
            log.warning("model.call", extra={**meta, "status": "error", "kind": exc.kind, "retryable": exc.retryable,
                                             "reason": mask((exc.detail or "")[:200]),
                                             "elapsed_ms": round((time.monotonic() - started) * 1000)})
            raise AppError(exc.kind, exc.message, retry_after=exc.retry_after, detail=exc.detail) from None
        usage = result.usage or {}
        cost = self.budget.cost(usage) if result.provider in BILLABLE else 0.0
        if cost:
            self.budget.record(cost)
        log.info("model.call", extra={**meta, "provider": result.provider, "model": result.model, "status": "ok",
                                      "elapsed_ms": round((time.monotonic() - started) * 1000),
                                      "tokens_in": usage.get("prompt_tokens"),
                                      "tokens_out": usage.get("completion_tokens"), "cost_usd": cost})
        return result.model_copy(update={"usage": {**usage, "cost_usd": cost}})
