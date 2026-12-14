import json
import time

import httpx
import openai

from ..models import LLMRequest, LLMResult
from .base import ProviderError


KEY_MESSAGES = ("API_KEY_INVALID", "valid API key", "API key not valid")


def _retry_after(error: openai.APIStatusError) -> float | None:
    value = error.response.headers.get("retry-after") if error.response is not None else None
    try:
        return float(value) if value else None
    except ValueError:
        return None


def to_provider_error(error: Exception) -> ProviderError:
    detail = f"{type(error).__name__}: {str(error)[:200]}"
    if isinstance(error, (openai.APITimeoutError, httpx.TimeoutException)):
        return ProviderError("timeout", "Модель не відповіла вчасно.", retryable=True, detail=detail)
    if isinstance(error, openai.RateLimitError):
        return ProviderError("rate_limit", "Перевищено ліміт запитів до моделі.", retryable="PerDay" not in str(error),
                             retry_after=_retry_after(error), detail=detail)
    if isinstance(error, (openai.AuthenticationError, openai.PermissionDeniedError)) or (
            isinstance(error, openai.BadRequestError) and any(m in str(error) for m in KEY_MESSAGES)):
        return ProviderError("auth", "Сервер не має доступу до моделі.", detail=detail)
    if isinstance(error, (openai.BadRequestError, openai.NotFoundError, openai.UnprocessableEntityError)):
        return ProviderError("bad_request", "Модель не прийняла запит.", detail=detail)
    if isinstance(error, (openai.APIConnectionError, openai.InternalServerError, httpx.TransportError)):
        return ProviderError("unavailable", "Сервіс моделі тимчасово недоступний.", retryable=True, detail=detail)
    if isinstance(error, openai.APIStatusError):
        retryable = error.status_code >= 500
        return ProviderError("unavailable" if retryable else "bad_request", "Збій сервісу моделі.",
                             retryable=retryable, detail=detail)
    return ProviderError("unavailable", "Непередбачений збій звертання до моделі.", detail=detail)


class OpenAICompatProvider:
    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float) -> None:
        self.model = model
        self.timeout = timeout
        self.client = openai.OpenAI(base_url=base_url, api_key=api_key or "no-key", max_retries=0,
                                    timeout=httpx.Timeout(timeout, connect=3.0))

    def params(self, request: LLMRequest) -> dict:
        return {"model": self.model, "messages": request.messages, "temperature": request.temperature,
                "max_tokens": request.max_tokens,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": request.schema_name.split("@")[0],
                                                    "schema": request.json_schema, "strict": True}}}

    def complete(self, request: LLMRequest, timeout: float | None = None) -> LLMResult:
        started = time.monotonic()
        try:
            limit = timeout or self.timeout
            client = self.client.with_options(timeout=httpx.Timeout(limit, connect=min(3.0, limit)))
            response = client.chat.completions.create(**self.params(request))
        except Exception as error:
            raise to_provider_error(error) from None
        if not response.choices:
            raise ProviderError("invalid_output", "Модель повернула порожню відповідь.", detail="no choices")
        choice = response.choices[0]
        text = choice.message.content or ""
        if choice.finish_reason == "length":
            raise ProviderError("invalid_output", "Відповідь моделі обірвалася.", detail="finish_reason=length")
        usage = response.usage.model_dump() if response.usage else None
        return LLMResult(text=text, provider=self.name, model=response.model or self.model, usage=usage,
                         elapsed=round(time.monotonic() - started, 3))
