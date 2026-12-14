# API

Усі маршрути, крім `/api/health` і `/`, вимагають заголовок `Authorization: Bearer <токен>`. Токен
визначає власника: студент бачить і змінює лише свої розбори й задачі.

Кожна відповідь має заголовок `X-Request-ID`; клієнт може передати свій (4-64 символи `[A-Za-z0-9._-]`).

## Єдиний формат помилки

```json
{"error": {"kind": "timeout", "message": "Модель не відповіла вчасно.", "retryable": true,
           "request_id": "a1b2c3d4e5f6", "retry_after": null, "fields": null}}
```

`fields` заповнюється лише для `validation`: `[{"field": "text", "message": "..."}]`.
Каталог видів і статусів у [errors.md](errors.md), той самий словник у `app/errors.py`.

## Маршрути

| Метод і шлях | Тіло | Успіх | Помилки |
|---|---|---|---|
| GET /api/health | - | 200 Health | - |
| GET /api/ui-config | - | 200 UiConfig: межі полів, предмети, переліки | 401 |
| POST /api/analyses | AnalyzeIn; заголовок `Idempotency-Key` необов'язковий | 202 Analysis (status=queued) | 401, 422, 429, 503 |
| GET /api/analyses | - | 200 [AnalysisSummary] останні 20 | 401 |
| GET /api/analyses/{id} | - | 200 Analysis | 401, 404 |
| GET /api/analyses/{id}/events | - | 200 text/event-stream | 401, 404 |
| POST /api/analyses/{id}/cancel | - | 200 Analysis (status=cancelled) | 401, 404, 409 |
| POST /api/tasks | TaskConfirm; заголовок `Idempotency-Key` обов'язковий | 201 Task (новий) або 200 Task (оновлено / повтор) | 401, 404, 409, 422 |
| GET /api/tasks | - | 200 [Task] за терміном | 401 |
| PATCH /api/tasks/{id} | TaskPatch (`done`) | 200 Task | 401, 404, 422 |

## Схеми

AnalyzeIn:
```json
{"subject": "ai", "posted": "2026-12-10", "text": "Нагадую по боргах: ПР5 і ПР6 ..."}
```
`subject` - ідентифікатор зі списку предметів власника; `posted` - дата не пізніше сьогодні;
`text` - 20-4000 символів після обрізання пробілів.

Analysis (тривала операція):
```json
{"id": "an_7f3c", "status": "queued|running|done|failed|cancelled", "stage": "extract|resolve|similar|null",
 "subject": "ai", "posted": "2026-12-10", "created_at": "...", "updated_at": "...",
 "result": Extraction | null, "error": ErrorBody | null, "origin": "main|fallback|cache|mock|recorded|null"}
```

Контракт тривалої операції: прийняти (POST → 202 з id), дізнатися стан (GET або SSE), скасувати
(POST /cancel, 409 якщо вже завершено). Після перезапуску сервера незавершені розбори стають `failed`
з видом `interrupted`.

SSE: події `status` ({status, stage}), `result` (Analysis), `error` (ErrorBody), `cancelled`.
Заголовок `Last-Event-ID` продовжує з місця обриву.

Extraction (структурований результат після перевірок коду):
```json
{"status": "ok|not_a_task|insufficient",
 "tasks": [{"title": "ПР5", "work_numbers": [5], "deadline_quote": "до п'ятниці",
            "deadline_date": "2026-12-11", "days_left": 1,
            "deliverables": ["repo_link"], "requirements": ["посилання в коментар"],
            "missing": [], "flags": [], "similar": []}],
 "warnings": []}
```

TaskConfirm:
```json
{"analysis_id": "an_7f3c", "card": 0, "replace_task_id": null,
 "edits": {"title": "...", "deadline_date": "2026-12-12", "deliverables": ["repo_link"]}}
```
Сервер повторно перевіряє правлену картку тими самими правилами. Збережена задача тримає і версію
моделі (`original`), і правлену (`edited: true`). Повтор з тим самим `Idempotency-Key` повертає той самий
запис, а не створює другий.

## Контракт провайдера

```python
class Provider(Protocol):
    name: str            # mock | openai | recorded
    model: str
    def complete(self, request: LLMRequest) -> LLMResult: ...
```

LLMRequest: `messages`, `schema_name`, `schema` (JSON Schema виходу), `temperature`, `max_tokens`,
`metadata` (request_id, attempt, case_id). LLMResult: `text` (сирий JSON), `model`, `provider`, `usage`,
`elapsed`. Збої лише як `ProviderError(kind, message, retryable, retry_after)`; види: `timeout`,
`rate_limit`, `unavailable`, `auth`, `bad_request`, `invalid_output`, `not_implemented`.

## Схема структурованого виходу моделі

Модель повертає `ModelExtraction` (поля без значень за замовчуванням, `additionalProperties: false`):

```json
{"status": "ok", "tasks": [{"title": "string", "work_numbers": [5],
  "deadline_quote": "string|null", "deliverables": ["repo_link"],
  "requirements": ["string"], "missing": ["deadline"]}]}
```

Дату `deadline_date`, `days_left`, `flags` і `similar` модель не повертає: їх додає код, тому
`Extraction` = `ModelExtraction` + поля коду.
