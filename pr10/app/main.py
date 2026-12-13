import json
import logging
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Iterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from . import gateway, jobs, limits, samples

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("web")

app = FastAPI(title="Помічник оператора - ПР10")

INDEX_PAGE = Path(__file__).parent / "templates" / "index.html"


class DraftIn(BaseModel):
    request_id: str
    client: str = "anonymous"


def error(request: Request, status: int, kind: str, message: str, retryable: bool = False,
          headers: dict | None = None) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    body = {"error": {"kind": kind, "message": message, "retryable": retryable, "request_id": request_id}}
    return JSONResponse(status_code=status, content=body, headers=headers)


@app.middleware("http")
async def request_id(request: Request, call_next):
    request.state.request_id = uuid.uuid4().hex[:10]
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(RequestValidationError)
async def bad_body(request: Request, exc: RequestValidationError):
    return error(request, 400, "bad_request", "Неправильний запит: перевірте поля request_id і client.")


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    kind = "not_found" if exc.status_code == 404 else "bad_request"
    return error(request, exc.status_code, kind, "Такої адреси немає." if exc.status_code == 404 else str(exc.detail))


@app.exception_handler(Exception)
async def crash(request: Request, exc: Exception):
    log.exception("request %s failed", getattr(request.state, "request_id", None))
    return error(request, 500, "internal", "Внутрішній збій застосунку. Спробуйте ще раз.", retryable=True)


def draft_to_dict(draft: jobs.Draft) -> dict:
    data = asdict(draft)
    data["events"] = len(draft.events)
    return data


@app.get("/", response_class=HTMLResponse)
def page() -> str:
    return INDEX_PAGE.read_text(encoding="utf-8")


@app.get("/api/health")
def api_health() -> dict:
    return {"gateway": gateway.settings(), "limits": limits.settings()}


@app.get("/api/requests")
def api_requests() -> list[dict]:
    return [samples.public(s) for s in samples.all_samples()]


@app.post("/api/drafts", status_code=202)
def api_create(payload: DraftIn, request: Request):
    sample = samples.get(payload.request_id)
    if sample is None:
        return error(request, 404, "not_found", f"Звернення {payload.request_id[:40]} не знайдено.")
    try:
        limits.acquire(payload.client[:100])
    except limits.RateLimited as limited:
        seconds = int(limited.retry_after + 0.999)
        return error(request, 429, "rate_limit",
                     f"Забагато чернеток за хвилину (не більше {limits.PER_MINUTE}). Повторіть через {seconds} с.",
                     retryable=True, headers={"Retry-After": str(seconds)})
    draft = jobs.start(sample, payload.client[:100])
    log.info("request %s: draft %s for %s", request.state.request_id, draft.draft_id, sample["id"])
    return draft_to_dict(draft)


@app.get("/api/drafts")
def api_drafts() -> list[dict]:
    return [draft_to_dict(d) for d in jobs.list_drafts()]


@app.get("/api/drafts/{draft_id}")
def api_draft(draft_id: str, request: Request):
    draft = jobs.get(draft_id)
    if draft is None:
        return error(request, 404, "not_found", "Чернетку не знайдено: можливо, її вже прибрано з переліку.")
    return draft_to_dict(draft)


@app.get("/api/drafts/{draft_id}/events")
def api_events(draft_id: str, request: Request):
    if jobs.get(draft_id) is None:
        return error(request, 404, "not_found", "Чернетку не знайдено.")
    try:
        since = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        since = 0

    def stream() -> Iterator[str]:
        yield "retry: 2000\n\n"
        for event in jobs.subscribe(draft_id, since):
            if event is None:
                yield ": ping\n\n"
                continue
            data = json.dumps(event["data"], ensure_ascii=False)
            yield f"id: {event['id']}\nevent: {event['event']}\ndata: {data}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/drafts/{draft_id}/cancel")
def api_cancel(draft_id: str, request: Request):
    try:
        return draft_to_dict(jobs.cancel(draft_id))
    except jobs.DraftNotFound:
        return error(request, 404, "not_found", "Чернетку не знайдено.")
    except jobs.DraftFinished as finished:
        return error(request, 409, "conflict", f"Чернетка вже завершена ({finished.status}), скасовувати нічого.")
