import datetime

from pydantic import ValidationError

from . import dates
from .errors import AppError
from .models import Extraction, LLMRequest, ModelExtraction, TaskCard

PROMPT_VERSION = "stub-0"
SCHEMA_NAME = "ModelExtraction@1"


def build_request(text: str, posted: datetime.date, request_id: str | None) -> LLMRequest:
    messages = [
        {"role": "system", "content": "Розбери оголошення у JSON за схемою."},
        {"role": "user", "content": f"Дата публікації: {posted.isoformat()}\n<<< {text} >>>"},
    ]
    return LLMRequest(messages=messages, schema_name=SCHEMA_NAME, json_schema=ModelExtraction.model_json_schema(),
                      metadata={"request_id": request_id, "prompt_version": PROMPT_VERSION})


def parse(raw: str) -> ModelExtraction:
    try:
        return ModelExtraction.model_validate_json(raw)
    except ValidationError as exc:
        raise AppError("invalid_output", detail=str(exc)[:300]) from None


def to_extraction(model: ModelExtraction, posted: datetime.date, today: datetime.date | None = None) -> Extraction:
    cards = []
    for task in model.tasks:
        deadline = dates.resolve(task.deadline_quote, posted)
        cards.append(TaskCard(**task.model_dump(), deadline_date=deadline,
                              days_left=dates.days_left(deadline, today)))
    return Extraction(status=model.status, tasks=cards)
