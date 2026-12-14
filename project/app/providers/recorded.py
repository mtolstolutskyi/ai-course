import datetime
import hashlib
import json
from pathlib import Path

from ..models import LLMRequest, LLMResult
from .base import Provider, ProviderError


def record_key(model: str, request: LLMRequest) -> str:
    payload = {"model": model, "messages": request.messages, "temperature": request.temperature,
               "max_tokens": request.max_tokens, "schema": request.schema_name}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:20]


class RecordedProvider:
    name = "recorded"

    def __init__(self, directory: Path, mode: str, model: str, inner: Provider | None) -> None:
        self.directory = directory
        self.mode = mode
        self.model = model
        self.inner = inner

    def _path(self, request: LLMRequest) -> Path:
        scenario = request.schema_name.split("@")[0].lower()
        return self.directory / scenario / f"{record_key(self.model, request)}.json"

    def complete(self, request: LLMRequest, timeout: float | None = None) -> LLMResult:
        path = self._path(request)
        if self.mode == "replay" or (self.mode == "record" and path.exists()):
            if not path.exists():
                raise ProviderError("unavailable", "Для цього запиту немає записаної відповіді.",
                                    detail=f"no recording {path.name}")
            data = json.loads(path.read_text(encoding="utf-8"))
            return LLMResult(text=data["result"], provider=self.name, model=data["model"], usage=data.get("usage"),
                             elapsed=0.0)
        result = self.inner.complete(request, timeout=timeout)
        if self.mode == "record":
            user = next((m["content"] for m in request.messages if m["role"] == "user"), "")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"request": {"schema": request.schema_name, "prompt_version":
                                                    request.metadata.get("prompt_version"), "user_head": user[:160]},
                                        "model": result.model, "result": result.text, "usage": result.usage,
                                        "recorded_at": datetime.date.today().isoformat()},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
        return result
