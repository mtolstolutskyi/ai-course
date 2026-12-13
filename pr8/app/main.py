import logging
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from shop import service

from . import assistant, llm, tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("web")

app = FastAPI(title="Помічник клієнта - ПР8")

INDEX_PAGE = Path(__file__).parent / "templates" / "index.html"


class AskRequest(BaseModel):
    customer_id: str
    question: str


def answer_to_dict(result: assistant.Answer) -> dict:
    return {
        "answer": result.text,
        "calls": [asdict(call) for call in result.calls],
        "rounds": result.rounds,
        "stopped": result.stopped,
        "model": result.model,
        "elapsed": result.elapsed,
        "usage": result.usage,
    }


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": message})


@app.get("/", response_class=HTMLResponse)
def page() -> str:
    return INDEX_PAGE.read_text(encoding="utf-8")


@app.get("/api/customers")
def api_customers() -> list[dict]:
    return service.list_customers()


@app.get("/api/tools")
def api_tools() -> list[dict]:
    return tools.specs()


@app.post("/api/reset")
def api_reset() -> dict:
    service.reset()
    return {"ok": True}


@app.post("/api/ask")
def api_ask(payload: AskRequest):
    known = {c["customer_id"] for c in service.list_customers()}
    if payload.customer_id not in known:
        return error(403, "Невідомий клієнт. Увійдіть у кабінет.")
    try:
        result = assistant.answer(payload.question, payload.customer_id)
    except assistant.EmptyQuestion:
        return error(400, "Напишіть, будь ласка, своє питання.")
    except llm.LLMError as problem:
        log.warning("llm error %s: %s", type(problem).__name__, str(problem.detail)[:300])
        return error(problem.status, problem.user_message)
    return answer_to_dict(result)
