import json
import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Iterator

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from . import settings as config
from . import telemetry
from .errors import AppError
from .models import AnalyzeIn, TaskConfirm, TaskPatch
from .service import Service

log = logging.getLogger("app.http")
STATIC = Path(__file__).parent / "static"
REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{4,64}$")
STARTED = time.monotonic()


def create_app(service: Service | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        app.state.service.hub.shutdown()

    app = FastAPI(title="Розбірник оголошень про завдання", lifespan=lifespan)
    if service is None:
        settings = config.get()
        telemetry.setup(settings.log_file, stdout=settings.app_env == "production")
        service = Service(settings)
    app.state.service = service
    if service.settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(service.settings.cors_origins),
                           allow_methods=["GET", "POST", "PATCH"], allow_headers=["Authorization", "Content-Type",
                                                                                  "Idempotency-Key"])

    def svc() -> Service:
        return app.state.service

    def owner(authorization: str | None = Header(default=None)) -> str:
        token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
        return svc().owner_for(token)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if REQUEST_ID.match(incoming) else telemetry.new_request_id()
        token = telemetry.request_id_var.set(request_id)
        started = time.perf_counter()
        status = 500
        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                log.error("http.unhandled", extra={"layer": "http", "path": request.url.path}, exc_info=exc)
                response = respond(AppError("internal"))
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            log.info("http.request", extra={"layer": "http", "method": request.method, "path": request.url.path,
                                            "status": status,
                                            "duration_ms": round((time.perf_counter() - started) * 1000, 1)})
            telemetry.request_id_var.reset(token)

    def respond(exc: AppError) -> JSONResponse:
        headers = {"Retry-After": str(round(exc.retry_after))} if exc.retry_after else None
        return JSONResponse(exc.body(telemetry.request_id_var.get()), status_code=exc.status, headers=headers)

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError):
        return respond(exc)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        fields = [{"field": str(e["loc"][-1]) if e.get("loc") else "body", "message": e.get("msg", "")}
                  for e in exc.errors()]
        return respond(AppError("validation", fields=fields))

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if exc.status_code == 404:
            return respond(AppError("not_found", "Такої адреси немає."))
        if exc.status_code == 405:
            return respond(AppError("bad_request", "Метод не підтримується."))
        return respond(AppError("bad_request"))

    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        log.error("http.unhandled", extra={"layer": "http", "path": request.url.path}, exc_info=exc)
        return respond(AppError("internal"))

    @app.get("/api/health")
    def health() -> dict:
        service = svc()
        s = service.settings
        storage_ok = service.store.ping()
        routes = service.gateway.status()
        main_open = routes[0]["breaker"] == "open"
        status = "ok" if storage_ok and not main_open and s.ai_enabled else "degraded"
        cache_entries = service.store.cache_count() if storage_ok else None
        vectors = service.store.count_vectors() if storage_ok else None
        return {"status": status, "version": s.app_version, "provider": s.llm_provider,
                "model": service.provider.model, "mode": s.mode, "prompt_version": s.prompt_version,
                "storage": "ok" if storage_ok else "error",
                "extra": {"llm": {"enabled": s.ai_enabled, "degraded_rules": s.degraded_rules, "routes": routes,
                                  "budget": service.budget.status(), "cache_entries": cache_entries},
                          "similar": {**service.similar.status(), "vectors": vectors}},
                "uptime_s": round(time.monotonic() - STARTED)}

    @app.get("/api/ready")
    def ready():
        if not svc().store.ping():
            return JSONResponse({"ready": False}, status_code=503)
        return {"ready": True, "version": svc().settings.app_version}

    @app.get("/api/ui-config")
    def ui_config(user: str = Depends(owner)):
        return svc().ui_config(user)

    @app.post("/api/analyses", status_code=202)
    def create(payload: AnalyzeIn, user: str = Depends(owner),
               idempotency_key: str | None = Header(default=None, max_length=80)):
        return svc().start_analysis(user, payload, telemetry.request_id_var.get(), idempotency_key)

    @app.get("/api/analyses")
    def analyses(user: str = Depends(owner)):
        return svc().list_analyses(user)

    @app.get("/api/analyses/{analysis_id}")
    def analysis(analysis_id: str, user: str = Depends(owner)):
        return svc().get_analysis(user, analysis_id).model_dump(mode="json")

    @app.get("/api/analyses/{analysis_id}/events")
    def events(analysis_id: str, request: Request, user: str = Depends(owner)):
        current = svc().get_analysis(user, analysis_id)
        try:
            since = int(request.headers.get("last-event-id") or 0)
        except ValueError:
            since = 0
        hub = svc().hub

        def stream() -> Iterator[str]:
            yield "retry: 2000\n\n"
            if not hub.known(analysis_id):
                name = {"done": "result", "failed": "error", "cancelled": "cancelled"}.get(current.status, "status")
                data = current.error.model_dump() if name == "error" else current.model_dump(mode="json")
                yield f"id: 1\nevent: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                return
            for event in hub.subscribe(analysis_id, since):
                if event is None:
                    yield ": ping\n\n"
                    continue
                yield f"id: {event['id']}\nevent: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/analyses/{analysis_id}/cancel")
    def cancel(analysis_id: str, user: str = Depends(owner)):
        return svc().cancel(user, analysis_id)

    @app.post("/api/tasks")
    def confirm(body: TaskConfirm, user: str = Depends(owner),
                idempotency_key: str | None = Header(default=None, max_length=80)):
        if not idempotency_key:
            raise AppError("bad_request", "Потрібен заголовок Idempotency-Key.")
        task, created = svc().confirm(user, body, idempotency_key)
        return JSONResponse(task.model_dump(mode="json"), status_code=201 if created else 200)

    @app.get("/api/tasks")
    def tasks(user: str = Depends(owner)):
        return [t.model_dump(mode="json") for t in svc().tasks(user)]

    @app.patch("/api/tasks/{task_id}")
    def patch(task_id: str, body: TaskPatch, user: str = Depends(owner)):
        return svc().set_done(user, task_id, body.done).model_dump(mode="json")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def build() -> FastAPI:
    try:
        return create_app()
    except config.ConfigError as exc:
        raise SystemExit(f"Помилка конфігурації: {exc}") from None

