import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

from .documents import Chunk

load_dotenv()

INDEX_DIR = Path(__file__).parent.parent / "index"

DEFAULT_TOP_K = int(os.getenv("SEARCH_TOP_K", "5"))
_threshold = os.getenv("SIMILARITY_THRESHOLD", "").strip()
SIMILARITY_THRESHOLD: float | None = float(_threshold) if _threshold else None

FILTER_FIELDS = {"title", "category", "product", "audience", "status", "updated", "section"}


class IndexMissing(Exception):
    pass


class UnknownFilter(ValueError):
    pass


@dataclass
class Hit:
    chunk: Chunk
    score: float


@dataclass
class SearchIndex:
    chunks: list[Chunk]
    vectors: np.ndarray
    model_name: str
    extra: dict = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.chunks)


def build(chunks: list[Chunk], vectors: np.ndarray, model_name: str) -> SearchIndex:
    if len(chunks) != vectors.shape[0]:
        raise ValueError(f"фрагментів {len(chunks)}, а векторів {vectors.shape[0]}")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return SearchIndex(chunks=chunks, vectors=(vectors / norms).astype(np.float32), model_name=model_name)


def save(index: SearchIndex, path: Path = INDEX_DIR) -> None:
    path.mkdir(parents=True, exist_ok=True)
    np.save(path / "vectors.npy", index.vectors)
    (path / "chunks.json").write_text(
        json.dumps([asdict(c) for c in index.chunks], ensure_ascii=False, indent=1), encoding="utf-8")
    meta = {"model_name": index.model_name, "count": len(index), "dim": int(index.vectors.shape[1])}
    (path / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def load(path: Path = INDEX_DIR) -> SearchIndex:
    files = [path / "vectors.npy", path / "chunks.json", path / "meta.json"]
    if not all(f.exists() for f in files):
        raise IndexMissing("індекс не збудовано, виконайте python ingest.py")
    vectors = np.load(path / "vectors.npy")
    chunks = [Chunk(**c) for c in json.loads((path / "chunks.json").read_text(encoding="utf-8"))]
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    if len(chunks) != vectors.shape[0]:
        raise IndexMissing("індекс пошкоджено, перебудуйте його")
    return SearchIndex(chunks=chunks, vectors=vectors, model_name=meta["model_name"])


def check_filters(filters: dict | None) -> dict:
    filters = {k: v for k, v in (filters or {}).items() if v not in (None, "")}
    unknown = set(filters) - FILTER_FIELDS
    if unknown:
        raise UnknownFilter("невідомі поля фільтра: " + ", ".join(sorted(unknown)))
    return filters


def matches(metadata: dict, filters: dict) -> bool:
    for key, value in filters.items():
        actual = str(metadata.get(key, ""))
        if key == "updated":
            if actual < str(value):
                return False
        elif actual.lower() != str(value).lower():
            return False
    return True


def search(
    index: SearchIndex,
    query_vector: np.ndarray,
    top_k: int = DEFAULT_TOP_K,
    filters: dict | None = None,
    threshold: float | None = SIMILARITY_THRESHOLD,
) -> list[Hit]:
    filters = check_filters(filters)
    allowed = np.array([matches(c.metadata, filters) for c in index.chunks])
    if not allowed.any():
        return []
    scores = np.where(allowed, index.vectors @ query_vector, -np.inf)
    order = np.argsort(-scores)
    hits = []
    for i in order[:top_k]:
        score = float(scores[i])
        if score == -np.inf:
            break
        if threshold is not None and score < threshold:
            break
        hits.append(Hit(chunk=index.chunks[i], score=round(score, 4)))
    return hits
