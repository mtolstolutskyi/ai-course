import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import llm

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Помічник служби підтримки - ПР4")

INDEX_PAGE = Path(__file__).parent / "templates" / "index.html"
CONTEXT_FILE = Path(__file__).parent.parent / "context.md"


class Turn(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str = ""
    history: list[Turn] = []


def load_context() -> str:
    return CONTEXT_FILE.read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return INDEX_PAGE.read_text(encoding="utf-8")


@app.post("/api/chat")
def api_chat(payload: ChatRequest):
    history = [turn.model_dump() for turn in payload.history]
    try:
        answer = llm.ask(payload.message, history, load_context())
    except llm.LLMError as error:
        return JSONResponse(status_code=error.status, content={"detail": error.user_message})
    answer.pop("raw", None)
    return answer
