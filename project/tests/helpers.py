import datetime
import json

from app.budget import Budget
from app.gateway import Gateway, Policy, Route
from app.models import LLMResult
from app.reliability import Breaker

TEXT = "Нагадую по боргах: ПР5 і ПР6 треба здати до п'ятниці, посилання на репозиторій кидайте в коментар."
POSTED = datetime.date(2026, 12, 10)


class Scripted:
    name = "openai"
    model = "scripted"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def complete(self, request, timeout=None):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LLMResult(text=answer, provider=self.name, model=self.model,
                         usage={"prompt_tokens": 700, "completion_tokens": 100})


def gateway(provider, tmp_path, limit=1.0, attempts=1):
    route = Route(provider, Breaker("main", 3, 60, 30), "main")
    return Gateway([route], Budget(tmp_path / "budget.json", limit, 0.10, 0.40),
                   Policy(max_attempts=attempts, backoff_base_s=0.01, backoff_cap_s=0.02))


def card(**over):
    base = {"title": "ПР5", "work_numbers": [5], "deadline_quote": "до п'ятниці", "deliverables": ["repo_link"],
            "requirements": [], "missing": []}
    return {**base, **over}


def answer(*cards, status="ok"):
    return json.dumps({"status": status, "tasks": list(cards)}, ensure_ascii=False)
