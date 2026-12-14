import json
import random
import re
import time

from ..models import LLMRequest, LLMResult
from .base import ProviderError

INPUT = re.compile(r"<<<\s*(.*?)\s*>>>", re.S)
WORK = re.compile(r"(?:пр|практичн\w*(?:\s+робот\w*)?|лаб\w*(?:\s+робот\w*)?|робот\w*)\s*№?\s*(\d{1,2})", re.I)
DEADLINE = re.compile(
    r"(?:до|не пізніше)\s+(?:\d{1,2}\.\d{1,2}(?:\.\d{2,4})?|\d{1,2}\s+[а-яіїє]+|кінця\s+тижня|"
    r"понеділка|вівторка|середи|четверга|п.ятниці|суботи|неділі)", re.I)
KEYWORDS = {
    "repo_link": ("репозитор", "git", "гіт", "посилання"),
    "report": ("звіт",),
    "file": ("файл", "pdf", "docx", ".pkt", "прикріп"),
    "in_person": ("особисто", "на парі", "показ"),
    "test": ("тест",),
    "comment": ("коментар",),
}


def baseline(text: str) -> dict:
    numbers = sorted({int(n) for n in WORK.findall(text) if 0 < int(n) < 100})
    quote = DEADLINE.search(text)
    lower = text.lower()
    deliverables = [k for k, words in KEYWORDS.items() if any(w in lower for w in words)]
    if not numbers and not quote:
        return {"status": "not_a_task", "tasks": []}
    missing = [m for m, absent in (("deadline", quote is None), ("deliverable", not deliverables),
                                   ("work_number", not numbers)) if absent]
    title = ", ".join(f"Робота {n}" for n in numbers) or "Завдання"
    task = {"title": title, "work_numbers": numbers, "deadline_quote": quote.group(0) if quote else None,
            "deliverables": deliverables, "requirements": [], "missing": missing}
    return {"status": "insufficient" if missing else "ok", "tasks": [task]}


class MockProvider:
    name = "mock"
    model = "mock-baseline-1"

    def __init__(self, delay_ms: int = 0, failure_rate: float = 0.0, failure_kind: str = "none",
                 model: str = "mock-baseline-1") -> None:
        self.model = model
        self.delay_ms = delay_ms
        self.failure_rate = failure_rate
        self.failure_kind = failure_kind

    def _failure(self, timeout: float | None) -> ProviderError | None:
        if self.failure_kind == "none" or self.failure_rate <= 0 or random.random() >= self.failure_rate:
            return None
        kind = self.failure_kind
        if kind == "rate_limit":
            return ProviderError("rate_limit", "Перевищено ліміт запитів до моделі.", retryable=True, retry_after=1)
        if kind == "rate_limit_day":
            return ProviderError("rate_limit", "Денний ліміт запитів до моделі вичерпано.", detail="PerDay")
        if kind == "timeout":
            time.sleep(timeout or 0)
            return ProviderError("timeout", "Модель не відповіла вчасно.", retryable=True)
        if kind == "auth":
            return ProviderError("auth", "Немає доступу до моделі.")
        if kind == "bad_request":
            return ProviderError("bad_request", "Модель не прийняла запит.")
        if kind == "unavailable":
            return ProviderError("unavailable", "Сервіс моделі тимчасово недоступний.", retryable=True)
        return None

    def complete(self, request: LLMRequest, timeout: float | None = None) -> LLMResult:
        started = time.monotonic()
        time.sleep(self.delay_ms / 1000)
        failure = self._failure(timeout)
        if failure:
            raise failure
        user = next((m["content"] for m in reversed(request.messages) if m["role"] == "user"), "")
        found = INPUT.search(user)
        payload = baseline(found.group(1) if found else user)
        text = json.dumps(payload, ensure_ascii=False)
        if self.failure_kind == "invalid_json" and self.failure_rate > 0 and random.random() < self.failure_rate:
            text = text[: len(text) // 2]
        prompt_chars = sum(len(m["content"]) for m in request.messages)
        return LLMResult(text=text, provider=self.name, model=self.model,
                         usage={"prompt_tokens": prompt_chars // 3, "completion_tokens": len(text) // 3},
                         elapsed=round(time.monotonic() - started, 3))
