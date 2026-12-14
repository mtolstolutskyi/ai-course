import datetime
import hashlib
import logging
import secrets
import time

from . import dates, jobs, orchestration, similar, storage
from .budget import Budget
from .errors import AppError
from .gateway import Gateway, Policy, Route
from .reliability import Breaker, Deadline, UserLimiter
from .models import (Analysis, AnalyzeIn, CardEdits, Extraction, Subject, Task, TaskCard, TaskConfirm,
                     UiConfig, TEXT_MAX, TEXT_MIN, MAX_TASKS)
from .providers import factory
from .providers.base import Provider
from .settings import Settings

log = logging.getLogger("app.service")

STAGES = ("extract", "resolve", "similar")
DEGRADABLE = {"unavailable", "timeout", "rate_limit", "busy", "budget"}


class Cancelled(Exception):
    pass


class OwnerCache:
    def __init__(self, store: storage.Storage, owner: str, ttl_s: float) -> None:
        self.store = store
        self.owner = owner
        self.ttl_s = ttl_s

    def get(self, key: str) -> dict | None:
        return self.store.cache_get(key, self.ttl_s)

    def put(self, key: str, model: str, value: dict) -> None:
        self.store.cache_put(key, self.owner, model, value)


class Service:
    def __init__(self, settings: Settings, store: storage.Storage | None = None,
                 provider: Provider | None = None) -> None:
        self.settings = settings
        self.store = store or storage.Storage(settings.db_path)
        chain = [(provider, "main")] if provider else factory.make_chain(settings)
        self.provider = chain[0][0]
        self.budget = Budget(settings.budget_file, settings.budget_daily_usd, settings.price_input_per_1m,
                             settings.price_output_per_1m)
        routes = [Route(p, Breaker(f"{origin}:{p.model}", settings.breaker_threshold, settings.breaker_window_s,
                                   settings.breaker_cooldown_s), origin) for p, origin in chain]
        policy = Policy(settings.llm_timeout_s, settings.llm_max_attempts, settings.backoff_base_s,
                        settings.backoff_cap_s, settings.llm_max_concurrency, settings.concurrency_wait_s)
        self.gateway = Gateway(routes, self.budget, policy)
        self.limiter = UserLimiter(settings.user_rate_per_min)
        self.similar = similar.make(settings)
        self.hub = jobs.Hub()
        self.store.seed_subjects(sorted(set(settings.access_tokens.values())))
        interrupted = self.store.interrupt_unfinished(
            {"kind": "interrupted", "message": AppError("interrupted").message, "retryable": True})
        if interrupted:
            log.warning("analysis.interrupted", extra={"count": interrupted})

    def owner_for(self, token: str | None) -> str:
        owner = next((name for known, name in self.settings.access_tokens.items()
                      if token and secrets.compare_digest(known.encode(), token.encode())), None)
        if not owner:
            raise AppError("unauthorized")
        return owner

    def ui_config(self, owner: str) -> UiConfig:
        from typing import get_args
        from .models import Deliverable, Missing
        today = datetime.date.today()
        return UiConfig(text_min=TEXT_MIN, text_max=TEXT_MAX, max_tasks=MAX_TASKS, posted_max=today,
                        posted_min=today - datetime.timedelta(days=366),
                        subjects=[Subject(**s) for s in self.store.subjects(owner)],
                        deliverables=list(get_args(Deliverable)), missing=list(get_args(Missing)),
                        mode=self.settings.mode)

    def subject_name(self, owner: str, subject: str) -> str:
        names = {s["id"]: s["name"] for s in self.store.subjects(owner)}
        if subject not in names:
            raise AppError("validation", fields=[{"field": "subject", "message": "Такого предмета немає у вашому списку."}])
        return names[subject]

    def process(self, owner: str, payload: AnalyzeIn, request_id: str | None, on_stage=lambda stage: None,
                is_cancelled=lambda: False) -> tuple[Extraction, str]:
        subject_name = self.subject_name(owner, payload.subject)
        deadline = Deadline(self.settings.request_timeout_s, self.settings.max_model_calls)
        on_stage("extract")
        extraction, origin = self.extract(owner, payload, subject_name, request_id, is_cancelled, deadline)
        if is_cancelled():
            raise Cancelled()
        on_stage("resolve")
        if is_cancelled():
            raise Cancelled()
        on_stage("similar")
        self.attach_similar(owner, payload.subject, extraction, deadline)
        return extraction, origin

    def extract(self, owner: str, payload: AnalyzeIn, subject_name: str, request_id: str | None, is_cancelled,
                deadline: Deadline) -> tuple[Extraction, str]:
        if not self.settings.ai_enabled:
            if not self.settings.degraded_rules:
                raise AppError("disabled")
            log.warning("degraded.ai_disabled", extra={"layer": "service", "fallback": "degraded"})
            return orchestration.extract_rules(payload.text, payload.posted), "degraded"
        cache = OwnerCache(self.store, owner, self.settings.cache_ttl_s) if self.settings.cache_ttl_s > 0 else None
        try:
            extraction, origin = orchestration.extract(
                self.gateway, payload.text, subject_name, payload.posted, self.settings.prompt_version, request_id,
                is_cancelled, deadline=deadline, owner=owner, cache=cache, fresh=payload.fresh)
        except AppError as exc:
            if exc.kind not in DEGRADABLE or not self.settings.degraded_rules or is_cancelled():
                raise
            log.warning("degraded.rules_after_error", extra={"layer": "service", "kind": exc.kind,
                                                             "fallback": "degraded"})
            return orchestration.extract_rules(payload.text, payload.posted), "degraded"
        return extraction, origin

    def attach_similar(self, owner: str, subject: str, extraction: Extraction, deadline: Deadline | None = None) -> None:
        if not extraction.tasks:
            return
        names = {s["id"]: s["name"] for s in self.store.subjects(owner)}
        model = self.similar.embedder.model
        stored = self.store.tasks_with_vectors(owner, model)
        unindexed = [t for t in stored if t["vector"] is None][:20]
        texts = [similar.card_text(names.get(subject, subject), c.title, c.work_numbers, c.requirements)
                 for c in extraction.tasks]
        texts += [similar.card_text(names.get(t["subject"], t["subject"]), t["title"], t["work_numbers"],
                                    t["requirements"]) for t in unindexed]
        vectors = self.similar.vectors(texts, deadline.left() if deadline else None)
        if vectors is not None:
            for task, text, vector in zip(unindexed, texts[len(extraction.tasks):], vectors[len(extraction.tasks):]):
                self.store.save_vector(owner, task["id"], model, digest(text), vector)
                task["vector"] = vector
        for i, card in enumerate(extraction.tasks):
            vector = vectors[i] if vectors is not None else None
            card.similar = self.similar.match(card, subject, vector, stored)
            card.similar_checked = vectors is not None
        if vectors is None:
            extraction.warnings.append("Схожі задачі перевірено лише за предметом і номерами робіт: "
                                       "пошук за змістом зараз недоступний.")

    def start_analysis(self, owner: str, payload: AnalyzeIn, request_id: str, idem_key: str | None) -> dict:
        self.subject_name(owner, payload.subject)
        self.limiter.check(owner)
        row, created = self.store.create_analysis(owner, request_id, payload.subject, payload.posted.isoformat(),
                                                  payload.text, idem_key)
        if created:
            self.hub.submit(row["id"], lambda: self._run(owner, row["id"], payload, request_id))
        return self.public(row)

    def _run(self, owner: str, analysis_id: str, payload: AnalyzeIn, request_id: str) -> None:
        from .telemetry import request_id_var
        token = request_id_var.set(request_id)
        started = time.monotonic()

        def stage(name: str) -> None:
            self.store.update_analysis(analysis_id, status="running", stage=name)
            self.hub.emit(analysis_id, "status", {"status": "running", "stage": name}, status="running")
            log.info("analysis.stage", extra={"layer": "service", "analysis_id": analysis_id, "stage": name})

        try:
            extraction, origin = self.process(owner, payload, request_id, stage, lambda: self.hub.is_cancelled(analysis_id))
            self.store.update_analysis(analysis_id, status="done", stage=None, origin=origin,
                                       result=extraction.model_dump(mode="json"))
            self.hub.emit(analysis_id, "result", self.get_analysis(owner, analysis_id).model_dump(mode="json"),
                          status="done")
            log.info("analysis.done", extra={"layer": "service", "analysis_id": analysis_id, "origin": origin,
                                             "tasks": len(extraction.tasks),
                                             "duration_ms": round((time.monotonic() - started) * 1000)})
        except Cancelled:
            self.store.update_analysis(analysis_id, status="cancelled", stage=None)
            self.hub.emit(analysis_id, "cancelled", {"status": "cancelled"}, status="cancelled")
            log.info("analysis.cancelled", extra={"layer": "service", "analysis_id": analysis_id})
        except Exception as exc:
            error = exc if isinstance(exc, AppError) else AppError("internal")
            body = error.body(request_id)["error"]
            self.store.update_analysis(analysis_id, status="failed", stage=None, error=body)
            self.hub.emit(analysis_id, "error", body, status="failed")
            log.log(logging.WARNING if isinstance(exc, AppError) else logging.ERROR, "analysis.failed",
                    extra={"layer": "service", "analysis_id": analysis_id, "kind": error.kind,
                           "retryable": error.retryable}, exc_info=not isinstance(exc, AppError))
        finally:
            request_id_var.reset(token)

    def public(self, row: dict) -> dict:
        data = {k: v for k, v in row.items() if k not in ("owner", "text", "idem_key")}
        return Analysis(**data).model_dump(mode="json")

    def get_analysis(self, owner: str, analysis_id: str) -> Analysis:
        row = self.store.get_analysis(owner, analysis_id)
        if row is None:
            raise AppError("not_found", "Розбір не знайдено.")
        return Analysis(**{k: v for k, v in row.items() if k not in ("owner", "text", "idem_key")})

    def list_analyses(self, owner: str) -> list[dict]:
        return [self.public(r) for r in self.store.list_analyses(owner)]

    def cancel(self, owner: str, analysis_id: str) -> dict:
        analysis = self.get_analysis(owner, analysis_id)
        if analysis.status in jobs.TERMINAL:
            raise AppError("conflict", f"Розбір уже завершено ({analysis.status}), скасовувати нічого.")
        self.hub.cancel(analysis_id)
        if analysis.status == "queued" or not self.hub.known(analysis_id):
            self.store.update_analysis(analysis_id, status="cancelled", stage=None)
            self.hub.emit(analysis_id, "cancelled", {"status": "cancelled"}, status="cancelled")
        return self.get_analysis(owner, analysis_id).model_dump(mode="json")

    def confirm(self, owner: str, body: TaskConfirm, idem_key: str) -> tuple[Task, bool]:
        existing = self.store.task_by_idem(owner, idem_key)
        if existing:
            return self._task(existing), False
        analysis = self.get_analysis(owner, body.analysis_id)
        if analysis.status != "done" or analysis.result is None:
            raise AppError("conflict", "Розбір ще не завершено: підтверджувати нічого.")
        if body.card >= len(analysis.result.tasks):
            raise AppError("validation", fields=[{"field": "card", "message": "Такої картки в розборі немає."}])
        if body.replace_task_id and self.store.get_task(owner, body.replace_task_id) is None:
            raise AppError("not_found", "Задачу для оновлення не знайдено.")
        card = analysis.result.tasks[body.card]
        final = apply_edits(card, body.edits, analysis.posted)
        task = {"subject": analysis.subject, "title": final.title, "work_numbers": final.work_numbers,
                "deadline_date": final.deadline_date.isoformat() if final.deadline_date else None,
                "deliverables": final.deliverables, "requirements": final.requirements,
                "deadline_quote": final.deadline_quote, "analysis_id": analysis.id, "card": body.card,
                "edited": int(final != card), "original": card.model_dump(mode="json")}
        row, created = self.store.save_task(owner, task, idem_key, body.replace_task_id)
        self.index_task(owner, row)
        log.info("task.saved", extra={"layer": "service", "task_id": row["id"], "analysis_id": analysis.id,
                                      "status": "created" if created and not body.replace_task_id else "updated"})
        return self._task(row), created and not body.replace_task_id

    def index_task(self, owner: str, row: dict) -> None:
        names = {s["id"]: s["name"] for s in self.store.subjects(owner)}
        text = similar.card_text(names.get(row["subject"], row["subject"]), row["title"], row["work_numbers"],
                                 row["requirements"])
        vectors = self.similar.vectors([text])
        if vectors:
            self.store.save_vector(owner, row["id"], self.similar.embedder.model, digest(text), vectors[0])

    def _task(self, row: dict) -> Task:
        deadline = datetime.date.fromisoformat(row["deadline_date"]) if row["deadline_date"] else None
        return Task(**{**row, "deadline_date": deadline, "days_left": dates.days_left(deadline),
                       "edited": bool(row["edited"]), "done": bool(row["done"])})

    def tasks(self, owner: str) -> list[Task]:
        return [self._task(r) for r in self.store.list_tasks(owner)]

    def set_done(self, owner: str, task_id: str, done: bool) -> Task:
        row = self.store.set_done(owner, task_id, done)
        if row is None:
            raise AppError("not_found", "Задачу не знайдено.")
        return self._task(row)


def apply_edits(card: TaskCard, edits: CardEdits, posted: datetime.date) -> TaskCard:
    changes = edits.model_dump(exclude_none=True)
    if not changes:
        return card
    if "title" in changes:
        changes["title"] = changes["title"].strip()
        if not changes["title"]:
            raise AppError("validation", fields=[{"field": "title", "message": "Назва не може бути порожньою."}])
    deadline = changes.get("deadline_date")
    if deadline and not (posted <= deadline <= posted + datetime.timedelta(days=orchestration.FAR_DAYS)):
        raise AppError("validation", fields=[{"field": "deadline_date", "message":
                                              "Термін має бути між датою публікації і півроком після неї."}])
    if any(orchestration.FORBIDDEN.search(r) or len(r) > 160 for r in changes.get("requirements", [])):
        raise AppError("validation", fields=[{"field": "requirements", "message": "Неприпустима вимога."}])
    if "deadline_date" in changes:
        changes["days_left"] = dates.days_left(changes["deadline_date"])
    merged = {**card.model_dump(), **changes}
    merged["missing"] = [m for m, absent in (("deadline", merged["deadline_date"] is None),
                                             ("deliverable", not merged["deliverables"]),
                                             ("work_number", not merged["work_numbers"])) if absent]
    return TaskCard(**merged)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
