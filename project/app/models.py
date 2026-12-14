import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Deliverable = Literal["repo_link", "file", "report", "in_person", "test", "comment", "other"]
Missing = Literal["deadline", "deliverable", "work_number"]
ExtractionStatus = Literal["ok", "not_a_task", "insufficient"]
AnalysisStatus = Literal["queued", "running", "done", "failed", "cancelled"]
Origin = Literal["main", "fallback", "cache", "mock", "recorded", "degraded"]

TEXT_MIN = 20
TEXT_MAX = 4000
MAX_TASKS = 5


class AnalyzeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_-]+$")
    posted: datetime.date
    text: str = Field(min_length=TEXT_MIN, max_length=TEXT_MAX)
    fresh: bool = False

    @field_validator("text", mode="before")
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("posted")
    @classmethod
    def not_future(cls, value: datetime.date) -> datetime.date:
        if value > datetime.date.today():
            raise ValueError("дата публікації не може бути в майбутньому")
        if value < datetime.date.today() - datetime.timedelta(days=366):
            raise ValueError("дата публікації старша за рік")
        return value


class ModelTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    work_numbers: list[int] = Field(max_length=10)
    deadline_quote: str | None = Field(max_length=200)
    deliverables: list[Deliverable] = Field(max_length=7)
    requirements: list[str] = Field(max_length=5)
    missing: list[Missing] = Field(max_length=3)

    @field_validator("work_numbers")
    @classmethod
    def numbers_range(cls, value: list[int]) -> list[int]:
        if any(n < 1 or n > 99 for n in value):
            raise ValueError("номер роботи має бути від 1 до 99")
        return value

    @field_validator("requirements")
    @classmethod
    def short_requirements(cls, value: list[str]) -> list[str]:
        if any(len(r) > 160 for r in value):
            raise ValueError("вимога довша за 160 символів")
        return value


class ModelExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: ExtractionStatus
    tasks: list[ModelTask] = Field(max_length=MAX_TASKS)


class Similar(BaseModel):
    task_id: str
    title: str
    deadline_date: datetime.date | None
    score: float
    reason: Literal["same_work", "deadline_changed", "similar_text"]


class TaskCard(ModelTask):
    deadline_date: datetime.date | None = None
    days_left: int | None = None
    flags: list[str] = Field(default_factory=list)
    similar: list[Similar] = Field(default_factory=list)
    similar_checked: bool = False


class Extraction(BaseModel):
    status: ExtractionStatus
    tasks: list[TaskCard]
    warnings: list[str] = Field(default_factory=list)


class ErrorInfo(BaseModel):
    kind: str
    message: str
    retryable: bool
    request_id: str | None = None
    retry_after: int | None = None
    fields: list[dict] | None = None


class ErrorBody(BaseModel):
    error: ErrorInfo


class Analysis(BaseModel):
    id: str
    status: AnalysisStatus
    stage: str | None = None
    subject: str
    posted: datetime.date
    created_at: str
    updated_at: str
    request_id: str | None = None
    origin: Origin | None = None
    result: Extraction | None = None
    error: ErrorInfo | None = None


class CardEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=120)
    deadline_date: datetime.date | None = None
    deliverables: list[Deliverable] | None = Field(default=None, max_length=7)
    requirements: list[str] | None = Field(default=None, max_length=5)


class TaskConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analysis_id: str = Field(min_length=3, max_length=40)
    card: int = Field(ge=0, lt=MAX_TASKS)
    replace_task_id: str | None = Field(default=None, max_length=40)
    edits: CardEdits = Field(default_factory=CardEdits)


class TaskPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    done: bool


class Task(BaseModel):
    id: str
    subject: str
    title: str
    work_numbers: list[int]
    deadline_date: datetime.date | None
    days_left: int | None
    deliverables: list[Deliverable]
    requirements: list[str]
    deadline_quote: str | None
    analysis_id: str
    edited: bool
    original: dict
    done: bool
    created_at: str
    updated_at: str


class Subject(BaseModel):
    id: str
    name: str


class UiConfig(BaseModel):
    text_min: int
    text_max: int
    posted_min: datetime.date
    posted_max: datetime.date
    max_tasks: int
    subjects: list[Subject]
    deliverables: list[str]
    missing: list[str]
    mode: str


class LLMRequest(BaseModel):
    messages: list[dict]
    schema_name: str
    json_schema: dict
    temperature: float = 0.0
    max_tokens: int = 800
    metadata: dict = Field(default_factory=dict)


class LLMResult(BaseModel):
    text: str
    provider: str
    model: str
    usage: dict | None = None
    elapsed: float | None = None
    origin: str = "main"
