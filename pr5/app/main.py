import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import embeddings, index, keyword

INDEX_PAGE = Path(__file__).parent / "templates" / "index.html"
MODES = ("semantic", "keyword", "both")
MAX_QUERY_LENGTH = 500


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.index = None
    app.state.keyword_index = None
    try:
        app.state.index = index.load()
        app.state.keyword_index = keyword.build(app.state.index.chunks)
        embeddings.get_model()
    except index.IndexMissing as error:
        print(f"Індекс не завантажено: {error}")
    yield


app = FastAPI(title="Пошук у базі знань - ПР5", lifespan=lifespan)


class SearchRequest(BaseModel):
    query: str = ""
    mode: str = "both"
    top_k: int = index.DEFAULT_TOP_K
    filters: dict = {}
    threshold: float | None = None


def hit_to_dict(hit: index.Hit) -> dict:
    return {
        "score": hit.score,
        "text": hit.chunk.text,
        "source": hit.chunk.source,
        "metadata": hit.chunk.metadata,
    }


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


@app.get("/", response_class=HTMLResponse)
def page() -> str:
    return INDEX_PAGE.read_text(encoding="utf-8")


@app.get("/api/status")
def api_status() -> dict:
    idx = app.state.index
    if idx is None:
        return {"ready": False, "hint": "індекс не збудовано - виконайте python ingest.py"}
    sources = {chunk.source for chunk in idx.chunks}
    return {"ready": True, "chunks": len(idx), "documents": len(sources), "model": idx.model_name}


@app.post("/api/search")
def api_search(payload: SearchRequest):
    query = payload.query.strip()
    if not query:
        return error(400, "Введіть запит.")
    if len(query) > MAX_QUERY_LENGTH:
        return error(413, "Запит занадто довгий.")
    if payload.mode not in MODES:
        return error(400, f"Невідомий режим: {payload.mode}")
    if not 1 <= payload.top_k <= 20:
        return error(400, "top_k має бути від 1 до 20.")
    idx = app.state.index
    if idx is None:
        return error(503, "Індекс не збудовано. Виконайте python ingest.py і перезапустіть застосунок.")
    if idx.model_name != embeddings.MODEL_NAME:
        return error(503, f"Індекс збудовано моделлю {idx.model_name}, а налаштовано {embeddings.MODEL_NAME}. Перебудуйте індекс.")

    result: dict = {"query": query, "semantic": None, "keyword": None, "elapsed": {}}
    threshold = payload.threshold if payload.threshold is not None else index.SIMILARITY_THRESHOLD
    try:
        if payload.mode in ("semantic", "both"):
            started = time.perf_counter()
            vector = embeddings.embed_query(query)
            hits = index.search(idx, vector, top_k=payload.top_k, filters=payload.filters, threshold=threshold)
            result["elapsed"]["semantic"] = round(time.perf_counter() - started, 4)
            result["semantic"] = [hit_to_dict(h) for h in hits]
        if payload.mode in ("keyword", "both"):
            started = time.perf_counter()
            hits = keyword.search(app.state.keyword_index, query, top_k=payload.top_k, filters=payload.filters)
            result["elapsed"]["keyword"] = round(time.perf_counter() - started, 4)
            result["keyword"] = [hit_to_dict(h) for h in hits]
    except index.UnknownFilter as problem:
        return error(400, str(problem))
    return result
