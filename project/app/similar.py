import hashlib
import logging
import math
import re
import time
from typing import Protocol

import httpx
import openai

from .errors import AppError
from .models import Similar, TaskCard
from .providers.openai_compat import to_provider_error
from .reliability import Breaker

log = logging.getLogger("app.similar")
TOKEN = re.compile(r"\w+", re.U)


class Embedder(Protocol):
    name: str
    model: str

    def embed(self, texts: list[str], timeout: float | None = None) -> list[list[float]]:
        ...


class EmbedError(Exception):
    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(kind)
        self.kind = kind
        self.detail = detail


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [round(x / norm, 6) for x in vector]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class HashEmbedder:
    name = "lexical"
    model = "trigram-hash-256"

    def __init__(self, fail: bool = False, fail_kind: str = "unavailable") -> None:
        self.fail = fail
        self.fail_kind = fail_kind

    def embed(self, texts: list[str], timeout: float | None = None) -> list[list[float]]:
        if self.fail:
            if self.fail_kind == "timeout":
                time.sleep(timeout or 0)
            raise EmbedError(self.fail_kind, "mock embedder failure")
        vectors = []
        for text in texts:
            vector = [0.0] * 256
            for word in TOKEN.findall(text.lower()):
                padded = f" {word[:6]} "
                for i in range(len(padded) - 2):
                    vector[int(hashlib.md5(padded[i:i + 3].encode()).hexdigest(), 16) % 256] += 1.0
            vectors.append(normalize(vector))
        return vectors


class ApiEmbedder:
    name = "gemini"

    def __init__(self, base_url: str, api_key: str, model: str, dimensions: int, timeout: float) -> None:
        self.model = model
        self.dimensions = dimensions
        self.client = openai.OpenAI(base_url=base_url, api_key=api_key or "no-key", max_retries=0,
                                    timeout=httpx.Timeout(timeout, connect=5.0))

    def embed(self, texts: list[str], timeout: float | None = None) -> list[list[float]]:
        try:
            client = self.client.with_options(timeout=httpx.Timeout(timeout, connect=min(3.0, timeout))) \
                if timeout else self.client
            response = client.embeddings.create(model=self.model, input=texts, dimensions=self.dimensions)
        except Exception as error:
            mapped = to_provider_error(error)
            raise EmbedError(mapped.kind, mapped.detail or "") from None
        if len(response.data) != len(texts):
            raise EmbedError("invalid_output", f"{len(response.data)} векторів на {len(texts)} текстів")
        return [normalize(d.embedding) for d in response.data]


def card_text(subject_name: str, title: str, numbers: list[int], requirements: list[str]) -> str:
    parts = [subject_name, title] + [f"робота {n}" for n in numbers] + requirements[:3]
    return ". ".join(p for p in parts if p)


class SimilarFinder:
    def __init__(self, embedder: Embedder, threshold: float, top_k: int, breaker: Breaker | None = None,
                 timeout_s: float = 8.0) -> None:
        self.embedder = embedder
        self.breaker = breaker or Breaker("embed", 3, 60, 30)
        self.timeout_s = timeout_s
        self.threshold = threshold
        self.top_k = top_k
        self.state = "ok"
        self.last_error: str | None = None

    def status(self) -> dict:
        return {"provider": self.embedder.name, "model": self.embedder.model, "state": self.state,
                "threshold": self.threshold, **self.breaker.status()}

    def vectors(self, texts: list[str], left_s: float | None = None) -> list[list[float]] | None:
        if not texts:
            return []
        timeout = min(self.timeout_s, left_s) if left_s is not None else self.timeout_s
        if timeout < 0.5 or not self.breaker.allow():
            self.state = "degraded"
            log.warning("similar.skip", extra={"layer": "similar", "provider": self.embedder.name,
                                               "breaker": self.breaker.state,
                                               "deadline_left_ms": round((left_s or 0) * 1000)})
            return None
        started = time.monotonic()
        try:
            result = self.embedder.embed(texts, timeout=timeout)
        except EmbedError as exc:
            self.breaker.failure(exc.kind)
            self.state, self.last_error = "degraded", exc.kind
            log.warning("similar.embed", extra={"layer": "similar", "provider": self.embedder.name,
                                                "model": self.embedder.model, "status": "error", "kind": exc.kind,
                                                "elapsed_ms": round((time.monotonic() - started) * 1000)})
            return None
        self.breaker.success()
        self.state = "ok"
        log.info("similar.embed", extra={"layer": "similar", "provider": self.embedder.name,
                                         "model": self.embedder.model, "status": "ok", "count": len(texts),
                                         "elapsed_ms": round((time.monotonic() - started) * 1000)})
        return result

    def match(self, card: TaskCard, subject: str, vector: list[float] | None, stored: list[dict]) -> list[Similar]:
        found: list[Similar] = []
        for task in stored:
            if task["done"]:
                continue
            overlap = subject == task["subject"] and bool(set(card.work_numbers) & set(task["work_numbers"]))
            if card.work_numbers and task["work_numbers"] and not overlap:
                continue
            score = cosine(vector, task["vector"]) if vector is not None and task.get("vector") else 0.0
            if not overlap and score < self.threshold:
                continue
            deadline = task["deadline_date"]
            if overlap:
                same = (card.deadline_date.isoformat() if card.deadline_date else None) == deadline
                reason = "same_work" if same or card.deadline_date is None else "deadline_changed"
            else:
                reason = "similar_text"
            found.append(Similar(task_id=task["id"], title=task["title"], deadline_date=deadline,
                                 score=round(score, 3),
                                 reason=reason))
        found.sort(key=lambda s: (s.reason == "similar_text", -s.score))
        return found[: self.top_k]


def make(settings) -> SimilarFinder:
    if settings.embed_provider == "openai":
        embedder: Embedder = ApiEmbedder(settings.llm_base_url, settings.llm_api_key, settings.embed_model,
                                         settings.embed_dimensions, settings.embed_timeout_s)
    else:
        embedder = HashEmbedder(fail=settings.embed_fail, fail_kind=settings.embed_fail_kind)
    breaker = Breaker("embed", settings.breaker_threshold, settings.breaker_window_s, settings.breaker_cooldown_s)
    return SimilarFinder(embedder, settings.similar_threshold, settings.similar_top_k, breaker,
                         settings.embed_timeout_s)
