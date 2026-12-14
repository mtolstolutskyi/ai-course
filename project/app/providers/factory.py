from ..settings import Settings
from .base import Provider


def make(settings: Settings) -> Provider:
    if settings.llm_provider == "mock":
        from .mock import MockProvider
        return MockProvider(settings.mock_delay_ms, settings.mock_failure_rate, settings.mock_failure_kind)
    from .openai_compat import OpenAICompatProvider
    real = OpenAICompatProvider(settings.llm_base_url, settings.llm_api_key, settings.llm_model, settings.llm_timeout_s)
    if settings.llm_provider == "openai":
        return real
    from .recorded import RecordedProvider
    return RecordedProvider(settings.recordings_dir, settings.record_mode, settings.llm_model, real)
