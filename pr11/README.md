# ПР11. Журнал, вартість, кеш і денний ліміт

Помічник оператора з ПР10, до якого додано структурований журнал, облік вартості кожного звертання, кеш відповідей і денний ліміт витрат.

## Запуск

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --reload
```

Сторінка: http://127.0.0.1:8000. Без ключа працює з `LLM_PROVIDER=mock`.

## Що зроблено

- `app/telemetry.py` - журнал у `logs/app.jsonl`, один запис на рядок. Ідентифікатор HTTP-запиту ставить проміжний шар, у фоновий потік він потрапляє через `contextvars.copy_context()` і ще явно в `Request.metadata`.
- Події: `http.request`, `draft.created`, `llm.cache`, `llm.attempt.start`, `llm.attempt.end`, `llm.retry`, `llm.fallback`, `llm.request` (підсумок), `draft.done` / `draft.failed` / `draft.cancelled`, `budget.warning`, `budget.exceeded`, `llm.budget_refused`. Текст звернень, факти, чернетки і ключ у журнал не пишуться: тільки ідентифікатори, довжини, токени, час, вартість.
- `app/costs.py` - вартість за `usage` (вхід, вихід, кешовані провайдером токени). Без `usage` (обрив, скасування) - оцінка за довжиною тексту з позначкою `cost_estimated`.
- `app/cache.py` - ключ: sha256 від провайдера, моделі, версії prompt, повідомлень, температури і `max_tokens`. Файл `state/cache.json` з атомарним записом, термін життя, витіснення найстаріших. Однакові запити в польоті чекають на перший. Не кешуються запасний варіант і обрізані відповіді. `fresh` оминає читання, але новий результат записується.
- `app/budget.py` - денний ліміт у `state/budget.json`, доба за локальним часом, попередження на `BUDGET_WARN_AT`, відмова `budget` з часом відновлення. Перевірка в шлюзі перед кожною платною спробою, облік після неї, включно з невдалими.
- `app/drafting.py` - `PROMPT_VERSION` = назва плюс хеш інструкції, тож будь-яка зміна тексту змінює ключ кешу.
- `GET /api/usage` - стан бюджету і кешу для панелі на сторінці.
- `eval/analyze.py` - розділи `summary`, `slow`, `failed`, `repeated`, `spend`, `cache`.
- `eval/run_scenarios.py` - сценарії перевірки, результати в `eval/scenarios.json`, висновки в `eval/findings.md`.
