import os

from dotenv import load_dotenv

load_dotenv()

PRICE_INPUT = float(os.getenv("LLM_PRICE_INPUT_PER_1M", "0.10"))
PRICE_OUTPUT = float(os.getenv("LLM_PRICE_OUTPUT_PER_1M", "0.40"))
_cached = os.getenv("LLM_PRICE_CACHED_INPUT_PER_1M", "")
PRICE_CACHED_INPUT = float(_cached) if _cached else PRICE_INPUT * 0.25
MOCK_BILLABLE = os.getenv("MOCK_BILLABLE", "1") == "1"
CHARS_PER_TOKEN = 3.0


def settings() -> dict:
    return {
        "input_per_1m": PRICE_INPUT,
        "output_per_1m": PRICE_OUTPUT,
        "cached_input_per_1m": PRICE_CACHED_INPUT,
        "mock_billable": MOCK_BILLABLE,
        "currency": "USD",
    }


def tokens(usage: dict | None) -> tuple[int, int, int] | None:
    if not usage or usage.get("prompt_tokens") is None:
        return None
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    total = int(usage.get("total_tokens") or 0)
    if total > prompt + completion:
        completion = total - prompt
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    return prompt, completion, min(cached, prompt)


def estimate(usage: dict | None, *, provider: str | None = None, model: str | None = None,
             text: str | None = None, prompt_chars: int | None = None) -> tuple[float | None, bool]:
    if provider == "mock" and not MOCK_BILLABLE:
        return 0.0, False
    counted = tokens(usage)
    estimated = counted is None
    if estimated:
        if not text and not prompt_chars:
            return None, True
        counted = (int((prompt_chars or 0) / CHARS_PER_TOKEN), int(len(text or "") / CHARS_PER_TOKEN), 0)
    prompt, completion, cached = counted
    cost = ((prompt - cached) * PRICE_INPUT + cached * PRICE_CACHED_INPUT + completion * PRICE_OUTPUT) / 1_000_000
    return round(cost, 8), estimated
