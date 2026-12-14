import os
import random
import re
import time
from typing import Iterator

from dotenv import load_dotenv

from .base import Chunk, ProviderError, Request, Result

load_dotenv()

FIRST_DELAY_MS = int(os.getenv("MOCK_FIRST_DELAY_MS", "600"))
DELAY_MS = int(os.getenv("MOCK_DELAY_MS", "40"))
FAILURE_RATE = float(os.getenv("MOCK_FAILURE_RATE", "0"))
FAILURE_KIND = os.getenv("MOCK_FAILURE_KIND", "unavailable")
FAIL_FIRST = int(os.getenv("MOCK_FAIL_FIRST", "0"))
RETRY_AFTER = float(os.getenv("MOCK_RETRY_AFTER", "2"))
BREAK_AFTER = int(os.getenv("MOCK_BREAK_AFTER", "6"))
HANG_SECONDS = 600

DEFAULT_TEXT = ("Добрий день! Дякуємо за звернення. Ми перевірили ваше питання й відповімо "
                "з подробицями найближчим часом.")


def _reply(request_id: str | None) -> str:
    from ..samples import get
    sample = get(request_id) if request_id else None
    return (sample or {}).get("reply_example") or DEFAULT_TEXT


class MockProvider:
    name = "mock"
    model = "mock-1"

    def _fails(self, request: Request) -> bool:
        attempt = int(request.metadata.get("attempt", 1))
        if FAIL_FIRST:
            return attempt <= FAIL_FIRST
        return FAILURE_RATE > 0 and random.random() < FAILURE_RATE

    def _failure(self, kind: str) -> ProviderError:
        if kind == "rate_limit":
            return ProviderError("rate_limit", "Перевищено ліміт запитів до моделі.", retryable=True,
                                 retry_after=RETRY_AFTER, detail=f"mock 429, retry-after {RETRY_AFTER}")
        if kind == "auth":
            return ProviderError("auth", "Немає доступу до моделі: перевірте ключ.", detail="mock 401")
        if kind == "bad_request":
            return ProviderError("bad_request", "Модель не прийняла запит.", detail="mock 400")
        if kind == "mid_stream":
            return ProviderError("unavailable", "Зʼєднання з моделлю обірвалося посеред відповіді.",
                                 retryable=True, detail="mock: обрив потоку")
        return ProviderError("unavailable", "Сервіс моделі тимчасово недоступний.", retryable=True, detail="mock 503")

    def _pieces(self, request: Request) -> list[str]:
        text = _reply(request.metadata.get("request_id"))
        words = re.findall(r"\S+\s*", text)
        return ["".join(words[i:i + 3]) for i in range(0, len(words), 3)]

    def stream(self, request: Request) -> Iterator[Chunk]:
        failing = self._fails(request)
        if failing and FAILURE_KIND == "timeout":
            time.sleep(HANG_SECONDS)
        time.sleep(FIRST_DELAY_MS / 1000)
        if failing and FAILURE_KIND not in ("mid_stream", "timeout"):
            raise self._failure(FAILURE_KIND)
        pieces = self._pieces(request)
        for n, piece in enumerate(pieces):
            if n:
                time.sleep(DELAY_MS / 1000)
            if failing and n == BREAK_AFTER:
                raise self._failure("mid_stream")
            yield Chunk(text=piece)
        text = "".join(pieces)
        yield Chunk(text="", finish_reason="stop",
                    usage={"prompt_tokens": sum(len(m["content"]) for m in request.messages) // 4,
                           "completion_tokens": len(text) // 4})

    def complete(self, request: Request) -> Result:
        started = time.monotonic()
        parts, usage = [], None
        for chunk in self.stream(request):
            parts.append(chunk.text)
            usage = chunk.usage or usage
        return Result(text="".join(parts), provider=self.name, model=self.model, usage=usage,
                      finish_reason="stop", elapsed=round(time.monotonic() - started, 3))
