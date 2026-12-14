from typing import Protocol

from ..models import LLMRequest, LLMResult


class ProviderError(Exception):
    def __init__(self, kind: str, message: str, *, retryable: bool = False, retry_after: float | None = None,
                 detail: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after
        self.detail = detail


class Provider(Protocol):
    name: str
    model: str

    def complete(self, request: LLMRequest) -> LLMResult:
        ...
