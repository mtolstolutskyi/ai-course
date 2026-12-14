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

log = logging.getLogger("app.similar")
TOKEN = re.compile(r"\w+", re.U)


class Embedder(Protocol):
    name: str
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]:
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

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.fail:
            raise EmbedError("unavailable", "mock embedder failure")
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

    def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            response = self.client.embeddings.create(model=self.model, input=texts, dimensions=self.dimensions)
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
    def __init__(self, embedder: Embedder, threshold: float, top_k: int) -> None:
        self.embedder = embedder
        self.threshold = threshold
        self.top_k = top_k
        self.state = "ok"
        self.last_error: str | None = None

    def status(self) -> dict:
        return {"provider": self.embedder.name, "model": self.embedder.model, "state": self.state,
                "threshold": self.threshold}

    def vectors(self, texts: list[str]) -> list[list[float]] | None:
        if not texts:
            return []
        started = time.monotonic()
        try:
            result = self.embedder.embed(texts)
        except EmbedError as exc:
            self.state, self.last_error = "degraded", exc.kind
            log.warning("similar.embed", extra={"layer": "similar", "provider": self.embedder.name,
                                                "model": self.embedder.model, "status": "error", "kind": exc.kind,
                                                "elapsed_ms": round((time.monotonic() - started) * 1000)})
            return None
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
        embedder = HashEmbedder(fail=settings.embed_fail)
    return SimilarFinder(embedder, settings.similar_threshold, settings.similar_top_k)
