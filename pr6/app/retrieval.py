import os
from dataclasses import dataclass

from dotenv import load_dotenv

from . import embeddings, index, keyword
from .documents import Chunk
from .index import Hit, SearchIndex
from .keyword import KeywordIndex

load_dotenv()

CONTEXT_CHUNKS = int(os.getenv("RAG_CONTEXT_CHUNKS", "4"))
CONTEXT_BUDGET = int(os.getenv("RAG_CONTEXT_BUDGET", "1500"))
SEARCH_TOP_K = int(os.getenv("SEARCH_TOP_K", "8"))
_threshold = os.getenv("SIMILARITY_THRESHOLD", "").strip()
THRESHOLD = float(_threshold) if _threshold else None
USE_KEYWORD = os.getenv("RAG_USE_KEYWORD", "1") == "1"
KEYWORD_MIN_SCORE = float(os.getenv("RAG_KEYWORD_MIN_SCORE", "6"))
RRF_K = 60
CHARS_PER_TOKEN = 5.0

REQUIRED_FILTERS = {"audience": "клієнти", "status": "чинний"}


@dataclass
class Source:
    ref: int
    chunk: Chunk
    score: float


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def safe_filters(filters: dict | None) -> dict:
    merged = dict(filters or {})
    merged.update(REQUIRED_FILTERS)
    return merged


def retrieve(
    query: str,
    index_: SearchIndex,
    keyword_index: KeywordIndex | None,
    filters: dict | None = None,
) -> list[Hit]:
    filters = safe_filters(filters)
    vector = embeddings.embed_query(query)
    semantic = index.search(index_, vector, top_k=SEARCH_TOP_K, filters=filters, threshold=None)
    lexical = []
    if USE_KEYWORD and keyword_index is not None:
        lexical = keyword.search(keyword_index, query, top_k=SEARCH_TOP_K, filters=filters)

    best_semantic = semantic[0].score if semantic else 0.0
    best_keyword = lexical[0].score if lexical else 0.0
    if THRESHOLD is not None and best_semantic < THRESHOLD and best_keyword < KEYWORD_MIN_SCORE:
        return []

    positions = {id(c): i for i, c in enumerate(index_.chunks)}
    similarity = index_.vectors @ vector
    fused: dict[int, float] = {}
    for rank, hit in enumerate(semantic):
        if THRESHOLD is not None and hit.score < THRESHOLD:
            continue
        fused[positions[id(hit.chunk)]] = fused.get(positions[id(hit.chunk)], 0) + 1 / (RRF_K + rank + 1)
    for rank, hit in enumerate(lexical):
        if hit.score < KEYWORD_MIN_SCORE:
            continue
        key = positions.get(id(hit.chunk))
        if key is not None:
            fused[key] = fused.get(key, 0) + 1 / (RRF_K + rank + 1)

    order = sorted(fused, key=lambda i: -fused[i])[:CONTEXT_CHUNKS]
    return [Hit(chunk=index_.chunks[i], score=round(float(similarity[i]), 4)) for i in order]


def label(ref: int, chunk: Chunk) -> str:
    updated = chunk.metadata.get("updated")
    return f"[{ref}] {chunk.source}" + (f", редакція від {updated}" if updated else "")


def build_context(hits: list[Hit], budget: int = CONTEXT_BUDGET) -> tuple[str, list[Source]]:
    blocks = []
    sources = []
    used = 0
    for hit in hits:
        ref = len(sources) + 1
        block = f"{label(ref, hit.chunk)}\n{hit.chunk.text}"
        cost = estimate_tokens(block)
        if used + cost > budget:
            continue
        blocks.append(block)
        sources.append(Source(ref=ref, chunk=hit.chunk, score=hit.score))
        used += cost
    return "\n\n".join(blocks), sources
