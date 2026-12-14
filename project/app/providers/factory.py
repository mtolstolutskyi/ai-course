from ..settings import Settings
from .base import Provider


def make(settings: Settings, model: str | None = None, fallback: bool = False) -> Provider:
    if settings.llm_provider == "mock":
        from .mock import MockProvider
        if fallback:
            return MockProvider(settings.mock_delay_ms, model=f"mock-fallback:{model}")
        return MockProvider(settings.mock_delay_ms, settings.mock_failure_rate, settings.mock_failure_kind)
    from .openai_compat import OpenAICompatProvider
    model = model or settings.llm_model
    real = OpenAICompatProvider(settings.llm_base_url, settings.llm_api_key, model, settings.llm_timeout_s)
    if settings.llm_provider == "openai":
        return real
    from .recorded import RecordedProvider
    return RecordedProvider(settings.recordings_dir, settings.record_mode, model, real)


def make_chain(settings: Settings) -> list[tuple[Provider, str]]:
    chain = [(make(settings), "main")]
    chain += [(make(settings, model, fallback=True), "fallback") for model in settings.llm_fallback_models]
    return chain
