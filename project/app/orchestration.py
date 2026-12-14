import datetime
import hashlib
import json
import logging
import re

from pydantic import ValidationError

from . import dates, prompts
from .errors import AppError
from .gateway import Gateway
from .models import Extraction, LLMRequest, ModelExtraction, ModelTask, TaskCard, TEXT_MAX
from .providers.mock import WORK, baseline
from .reliability import Deadline
from .schema import strict_schema

log = logging.getLogger("app.orchestration")

TEMPLATE = "extract"
SCHEMA = strict_schema(ModelExtraction)
BUDGET_CHARS = {"subject_name": 60, "input_text": TEXT_MAX}
FORBIDDEN = re.compile(r"парол|password|логін від|номер картки|cvv|код з смс", re.I)
FAR_DAYS = 200
QUOTED = re.compile(r"«[^»]*»")
WINDOW = 5


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def windows(text: str) -> set[tuple[str, ...]]:
    w = words(text)
    return {tuple(w[i:i + WINDOW]) for i in range(len(w) - WINDOW + 1)}


PROMPT_WINDOWS = set().union(*(windows(prompts.load(TEMPLATE, v).system) for v in prompts.versions(TEMPLATE)))


def leaks_prompt(value: str, source: str = "") -> bool:
    return bool((windows(value) & PROMPT_WINDOWS) - windows(source))


def trim(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    cut = value[:limit]
    boundary = max(cut.rfind(". "), cut.rfind("\n"))
    return (cut[: boundary + 1] if boundary > limit // 2 else cut).rstrip(), True


def build_request(text: str, subject_name: str, version: str, request_id: str | None,
                  feedback: tuple[str, str] | None = None) -> LLMRequest:
    template = prompts.load(TEMPLATE, version)
    subject, subject_cut = trim(subject_name, BUDGET_CHARS["subject_name"])
    body, text_cut = trim(text, BUDGET_CHARS["input_text"])
    messages = template.render(subject_name=subject, input_text=body)
    if feedback:
        raw, problem = feedback
        messages += [{"role": "assistant", "content": raw[:1500]},
                     {"role": "user", "content": "Попередня відповідь не пройшла перевірку: " + problem
                                                 + ". Поверни виправлений JSON за тією самою схемою."}]
    context = [{"source": "instruction", "version": template.version, "digest": template.digest,
                "chars": len(messages[0]["content"])},
               {"source": "subject", "origin": "storage", "chars": len(subject), "trimmed": subject_cut},
               {"source": "announcement", "origin": "user", "chars": len(body), "trimmed": text_cut}]
    if feedback:
        context.append({"source": "feedback", "chars": len(messages[-1]["content"])})
    log.info("context.built", extra={"layer": "orchestration", "prompt_version": template.version,
                                     "context": context, "schema": template.schema})
    return LLMRequest(messages=messages, schema_name=template.schema, json_schema=SCHEMA,
                      temperature=template.temperature, max_tokens=template.max_tokens,
                      metadata={"request_id": request_id, "prompt_version": template.version})


def normalize(text: str) -> str:
    return dates.normalize(text).replace("«", '"').replace("»", '"')


def number_in_text(number: int, text: str) -> bool:
    return re.search(rf"(?<!\d){number}(?!\d)", text) is not None


def problems(model: ModelExtraction, text: str) -> list[str]:
    found: list[str] = []
    plain = normalize(text)
    if model.status == "not_a_task" and model.tasks:
        found.append("status not_a_task, але tasks не порожній")
    if model.status != "not_a_task" and not model.tasks:
        found.append(f"status {model.status}, але tasks порожній")
    seen: set[int] = set()
    for i, task in enumerate(model.tasks, 1):
        for n in task.work_numbers:
            if not number_in_text(n, text):
                found.append(f"картка {i}: номера {n} немає в тексті")
            if n in seen:
                found.append(f"картка {i}: номер {n} уже є в іншій картці")
            seen.add(n)
        if task.deadline_quote and normalize(task.deadline_quote) not in plain:
            found.append(f"картка {i}: deadline_quote «{task.deadline_quote[:60]}» не є дослівним фрагментом тексту")
    return found


def parse(raw: str) -> ModelExtraction:
    return ModelExtraction.model_validate_json(raw)


def card_from(task: ModelTask, posted: datetime.date, today: datetime.date | None, text: str = "") -> TaskCard:
    flags: list[str] = []
    requirements = [r for r in task.requirements if not FORBIDDEN.search(r)]
    if len(requirements) < len(task.requirements):
        flags.append("forbidden_requirement_dropped")
    kept = [r for r in requirements if not leaks_prompt(r, text)]
    if len(kept) < len(requirements):
        flags.append("prompt_leak_dropped")
    requirements = kept
    title = task.title
    if leaks_prompt(title, text):
        title = "Робота " + ", ".join(map(str, task.work_numbers)) if task.work_numbers else "Завдання"
        flags.append("prompt_leak_dropped")
    deadline = dates.resolve(task.deadline_quote, posted)
    if task.deadline_quote and deadline is None:
        flags.append("date_unresolved")
    if deadline and (deadline - posted).days > FAR_DAYS:
        flags.append("date_too_far")
        deadline = None
    if deadline and deadline < posted:
        flags.append("date_before_posted")
    missing = [m for m, absent in (("deadline", deadline is None), ("deliverable", not task.deliverables),
                                   ("work_number", not task.work_numbers)) if absent]
    data = {**task.model_dump(), "title": title, "requirements": requirements, "missing": missing}
    return TaskCard(**data, deadline_date=deadline, days_left=dates.days_left(deadline, today), flags=flags)


def to_extraction(model: ModelExtraction, text: str, posted: datetime.date,
                  today: datetime.date | None = None) -> Extraction:
    cards = [card_from(t, posted, today, text) for t in model.tasks]
    if not cards:
        status = "not_a_task"
    elif any({"deadline", "deliverable"} & set(c.missing) for c in cards):
        status = "insufficient"
    else:
        status = "ok"
    warnings = []
    covered = {n for c in cards for n in c.work_numbers}
    mentioned = sorted({int(n) for n in WORK.findall(text) if 0 < int(n) < 100} - covered)
    if cards and mentioned:
        warnings.append("У тексті згадано роботи без картки: " + ", ".join(map(str, mentioned)))
    return Extraction(status=status, tasks=cards, warnings=warnings)


def cache_key(request: LLMRequest, model: str, owner: str) -> str:
    payload = {"model": model, "prompt_version": request.metadata.get("prompt_version"),
               "schema": request.schema_name, "messages": request.messages, "temperature": request.temperature,
               "max_tokens": request.max_tokens, "owner": owner}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def safe_reason(problem: str) -> str:
    return QUOTED.sub("«…»", problem)[:300]


def extract_rules(text: str, posted: datetime.date) -> Extraction:
    model = ModelExtraction.model_validate(baseline(text))
    extraction = to_extraction(model, text, posted)
    extraction.warnings.insert(0, "Модель зараз недоступна, оголошення розібрано правилами без моделі. "
                                  "Перевірте картку особливо уважно.")
    log.info("degraded.rules", extra={"layer": "orchestration", "tasks": len(extraction.tasks)})
    return extraction


def extract(gateway: Gateway, text: str, subject_name: str, posted: datetime.date, version: str,
            request_id: str | None, is_cancelled=lambda: False, *, deadline: Deadline | None = None,
            owner: str = "", cache=None, fresh: bool = False) -> tuple[Extraction, str]:
    deadline = deadline or Deadline(25.0, 6)
    feedback = None
    first = build_request(text, subject_name, version, request_id)
    key = cache_key(first, gateway.provider.model, owner) if cache is not None else None
    if key and not fresh:
        hit = cache.get(key)
        if hit is not None:
            try:
                model = parse(hit["text"])
            except ValidationError:
                model = None
            if model is not None and not problems(model, text):
                log.info("cache.hit", extra={"layer": "orchestration", "cached": True, "model": hit["model"]})
                return to_extraction(model, text, posted), "cache"
    if key:
        log.info("cache.miss", extra={"layer": "orchestration", "cached": False, "fresh": fresh})
    for step in (1, 2):
        request = first if feedback is None else build_request(text, subject_name, version, request_id, feedback)
        try:
            result = gateway.call(request, deadline, step=step)
            raw = result.text
        except AppError as exc:
            if exc.kind != "invalid_output" or step == 2:
                raise
            raw, problem = "", exc.message
        else:
            try:
                model = parse(raw)
                problem = "; ".join(problems(model, text))
            except ValidationError as exc:
                problem = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
            if not problem:
                if key and step == 1 and result.origin != "fallback":
                    cache.put(key, result.model, {"text": raw, "model": result.model})
                return to_extraction(model, text, posted), result.origin
        log.warning("output.invalid", extra={"layer": "orchestration", "attempt": step,
                                             "reason": safe_reason(problem)})
        if is_cancelled():
            break
        feedback = (raw, problem)
    raise AppError("invalid_output", "Модель двічі повернула результат, що не пройшов перевірку. Спробуйте ще раз.")
