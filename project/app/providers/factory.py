from ..settings import Settings
from .base import Provider


def make(settings: Settings) -> Provider:
    if settings.llm_provider == "mock":
        from .mock import MockProvider
        return MockProvider(settings.mock_delay_ms, settings.mock_failure_rate, settings.mock_failure_kind)
    if settings.llm_provider == "openai":
        from .openai_compat import OpenAICompatProvider
        return OpenAICompatProvider(settings.llm_base_url, settings.llm_api_key, settings.llm_model,
                                    settings.llm_timeout_s)
    from .base import ProviderError

    class NotReady:
        name = settings.llm_provider
        model = settings.llm_model

        def complete(self, request):
            raise ProviderError("not_implemented", "Записаний провайдер з'явиться в ПР15.")

    return NotReady()
