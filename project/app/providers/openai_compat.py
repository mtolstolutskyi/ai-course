from ..models import LLMRequest, LLMResult
from .base import ProviderError


class OpenAICompatProvider:
    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float) -> None:
        self.model = model

    def complete(self, request: LLMRequest) -> LLMResult:
        raise ProviderError("not_implemented", "Справжній провайдер з'явиться в ПР15.")
