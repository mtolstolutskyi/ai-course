import logging
import time
from typing import Iterator

import openai

from .base import Chunk, ProviderError, Request, Result

log = logging.getLogger("provider.openai")


def _retry_after(error: openai.APIStatusError) -> float | None:
    value = error.response.headers.get("retry-after") if error.response is not None else None
    try:
        return float(value) if value else None
    except ValueError:
        return None


def to_provider_error(error: Exception) -> ProviderError:
    detail = f"{type(error).__name__}: {str(error)[:300]}"
    transport = type(error).__module__.split(".")[0].startswith("httpx")
    if isinstance(error, openai.APITimeoutError) or (transport and "Timeout" in type(error).__name__):
        return ProviderError("timeout", "Модель не відповіла вчасно.", retryable=True, detail=detail)
    if isinstance(error, openai.RateLimitError):
        daily = "PerDay" in str(error)
        return ProviderError("rate_limit", "Перевищено ліміт запитів до моделі.", retryable=not daily,
                             retry_after=_retry_after(error), detail=detail)
    if isinstance(error, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return ProviderError("auth", "Немає доступу до моделі: перевірте ключ.", detail=detail)
    if isinstance(error, (openai.BadRequestError, openai.NotFoundError, openai.UnprocessableEntityError)):
        return ProviderError("bad_request", "Модель не прийняла запит.", detail=detail)
    if isinstance(error, (openai.APIConnectionError, openai.InternalServerError)) or transport:
        return ProviderError("unavailable", "Сервіс моделі тимчасово недоступний.", retryable=True, detail=detail)
    if isinstance(error, openai.APIStatusError):
        retryable = error.status_code >= 500
        return ProviderError("unavailable" if retryable else "unknown", "Збій сервісу моделі.",
                             retryable=retryable, detail=detail)
    return ProviderError("unknown", "Непередбачений збій сервісу моделі.", detail=detail)


class OpenAICompatProvider:
    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float) -> None:
        self.model = model
        self.client = openai.OpenAI(base_url=base_url, api_key=api_key or "no-key", max_retries=0, timeout=timeout)

    def _params(self, request: Request) -> dict:
        return {"model": request.model or self.model, "messages": request.messages,
                "max_tokens": request.max_tokens, "temperature": request.temperature}

    def complete(self, request: Request) -> Result:
        started = time.monotonic()
        try:
            response = self.client.chat.completions.create(**self._params(request))
        except Exception as error:
            raise to_provider_error(error) from None
        if not response.choices:
            raise ProviderError("unknown", "Модель повернула порожню відповідь.", detail="no choices")
        usage = response.usage.model_dump() if response.usage else None
        return Result(text=response.choices[0].message.content or "", provider=self.name,
                      model=response.model or self.model, usage=usage,
                      finish_reason=response.choices[0].finish_reason, elapsed=round(time.monotonic() - started, 3))

    def stream(self, request: Request) -> Iterator[Chunk]:
        try:
            response = self.client.chat.completions.create(**self._params(request), stream=True,
                                                           stream_options={"include_usage": True})
        except Exception as error:
            raise to_provider_error(error) from None
        try:
            for event in response:
                usage = event.usage.model_dump() if getattr(event, "usage", None) else None
                if event.choices:
                    choice = event.choices[0]
                    yield Chunk(text=choice.delta.content or "", usage=usage, finish_reason=choice.finish_reason)
                elif usage:
                    yield Chunk(text="", usage=usage)
        except ProviderError:
            raise
        except GeneratorExit:
            raise
        except Exception as error:
            raise to_provider_error(error) from None
        finally:
            response.close()
