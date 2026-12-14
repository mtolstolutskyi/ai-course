import logging
import time

from .errors import AppError
from .models import LLMRequest, LLMResult
from .providers.base import Provider, ProviderError

log = logging.getLogger("app.gateway")


def call(provider: Provider, request: LLMRequest) -> LLMResult:
    started = time.monotonic()
    try:
        result = provider.complete(request)
    except ProviderError as exc:
        log.warning("model.call", extra={"layer": "gateway", "provider": provider.name, "model": provider.model,
                                         "status": "error", "kind": exc.kind, "retryable": exc.retryable,
                                         "elapsed_ms": round((time.monotonic() - started) * 1000)})
        raise AppError(exc.kind, exc.message, retry_after=exc.retry_after, detail=exc.detail) from None
    usage = result.usage or {}
    log.info("model.call", extra={"layer": "gateway", "provider": result.provider, "model": result.model,
                                  "status": "ok", "elapsed_ms": round((time.monotonic() - started) * 1000),
                                  "tokens_in": usage.get("prompt_tokens"), "tokens_out": usage.get("completion_tokens"),
                                  "prompt_version": request.metadata.get("prompt_version")})
    return result
