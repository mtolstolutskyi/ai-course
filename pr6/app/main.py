import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import embeddings, index, keyword, llm, rag

logging.basicConfig(level=logging.INFO)

INDEX_PAGE = Path(__file__).parent / "templates" / "index.html"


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


app = FastAPI(title="Помічник за базою знань - ПР6", lifespan=lifespan)


class AskRequest(BaseModel):
    question: str = ""
    filters: dict = {}


def hit_to_dict(hit: index.Hit) -> dict:
    return {"score": hit.score, "text": hit.chunk.text, "source": hit.chunk.source, "metadata": hit.chunk.metadata}


def answer_to_dict(result: rag.Answer) -> dict:
    return {
        "answer": result.text,
        "found": result.found,
        "sources": [
            {"ref": s.ref, "score": s.score, "source": s.chunk.source, "metadata": s.chunk.metadata, "text": s.chunk.text}
            for s in result.sources
        ],
        "retrieved": [hit_to_dict(h) for h in result.retrieved],
        "model": result.model,
        "elapsed": result.elapsed,
        "usage": result.usage,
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


@app.post("/api/ask")
def api_ask(payload: AskRequest):
    if app.state.index is None:
        return error(503, "Індекс не збудовано. Виконайте python ingest.py і перезапустіть застосунок.")
    try:
        result = rag.answer(payload.question, app.state.index, app.state.keyword_index, filters=payload.filters)
    except rag.EmptyQuestion:
        return error(400, "Напишіть, будь ласка, своє питання.")
    except rag.QuestionTooLong:
        return error(413, "Питання занадто довге, скоротіть його.")
    except index.UnknownFilter as problem:
        return error(400, str(problem))
    except llm.LLMError as problem:
        return error(problem.status, problem.user_message)
    return answer_to_dict(result)
