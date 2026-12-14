# Розбірник оголошень про завдання

Індивідуальний проєкт з курсу «Розробка застосунків зі штучним інтелектом».
Толстолуцький Михайло, КН-41Ф.

Студент вставляє текст оголошення викладача (пост у Classroom, повідомлення старости, лист) і отримує
картки задач: яка робота, до якого числа, що саме здати. Перед додаванням у план застосунок показує, чи така
задача вже є, і студент сам підтверджує збереження.

## Адреса і доступ

Розгорнута версія: https://announcement-parser.onrender.com (Render Free: після 15 хв без запитів
засинає, перший запит до хвилини). Токен доступу видаю окремо; без нього відкриваються лише сторінка,
`/api/health` і `/api/ready`.

## Швидкий запуск без ключа

Потрібен Python 3.12 (версія в `.python-version`). Команди для Windows PowerShell, з теки `project`:

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env
.venv\Scripts\python -m app.init_data
.venv\Scripts\python -m app
```

На Linux і macOS: `.venv/bin/python` замість `.venv\Scripts\python`, `cp` замість `copy`.

Відкрити http://127.0.0.1:8000, у поле «Токен доступу» ввести токен з `ACCESS_TOKENS` у `.env`
(у зразку `demo-token-123`). У режимі `LLM_PROVIDER=mock` модель не викликається: підставний провайдер
розбирає текст простими правилами. Перевірка: http://127.0.0.1:8000/api/health.

Тести (без мережі): `.venv\Scripts\python -m pytest`.

## Запуск зі справжньою моделлю

У `.env`: `LLM_PROVIDER=openai`, `LLM_API_KEY=<ключ Gemini з Google AI Studio>`, за бажанням
`EMBED_PROVIDER=openai`. Модель і шаблон за замовчуванням - `gemini-3.5-flash-lite` і `v2`, ті, що
пройшли фінальний прогін. Перевірка на справжній моделі: `LIVE_TESTS=1` і `pytest -m live`.

## Змінні середовища

Повний перелік з поясненнями - [.env.example](.env.example). Найважливіші:

| Змінна | Що задає |
|---|---|
| `APP_ENV` | `development` або `production`; у production без обов'язкових змінних застосунок не стартує |
| `HOST`, `PORT` | адреса й порт сервера |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `PROMPT_VERSION` | провайдер, модель, ключ, версія шаблону |
| `ACCESS_TOKENS` | користувачі й токени `ім'я:токен` через кому |
| `BUDGET_DAILY_USD`, `USER_RATE_PER_MIN` | денний бюджет і ліміт розборів на користувача |
| `AI_ENABLED` | вимикач моделі (0 - розбір правилами) |
| `CORS_ORIGINS`, `DATA_DIR` | дозволені адреси браузера і тека для бази, бюджету й журналу |

## Команди

| Команда | Що робить |
|---|---|
| `python -m app.init_data` | створює базу і демо-предмети, безпечно запускати повторно |
| `python -m app` | сервер, один процес (чому один - [deployment.md](docs/deployment.md)) |
| `pytest` | усі тести без мережі |
| `python eval/run.py --target extract --cases eval/cases.json --k 3` | набір прикладів на моделі |
| `python scripts/smoke.py <адреса>` (з `SMOKE_TOKEN`) | димова перевірка розгорнутої версії |

## Розгортання

Render, Blueprint з `render.yaml` у корені репозиторію: секрети `LLM_API_KEY` і `ACCESS_TOKENS` вводяться в
панелі. Після розгортання - `SMOKE_TOKEN=<токен> python scripts/smoke.py https://announcement-parser.onrender.com`.
Відкат: Render → Events → Rollback або Deploy a specific commit. Докладно - [deployment.md](docs/deployment.md).

## Відомі обмеження

- На Render Free дані не зберігаються між перезапусками: план і історія розборів демонстраційні.
- Перший запит після засинання - до хвилини.
- Вказівку в тексті з датою, яка дослівно є в тексті, код не відрізнить від справжнього терміну (див.
  [evaluation.md](docs/evaluation.md), розділ 9); людина бачить цитату і підтверджує картку.
- Безкоштовний рівень Gemini: близько 21 виклику за хвилину і денна квота на ключ.

## Структура

| Шлях | Що там |
|---|---|
| app/main.py | HTTP-маршрути, health, єдиний формат помилки |
| app/service.py | сценарій без HTTP |
| app/jobs.py | фонові розбори й події |
| app/orchestration.py | запит до моделі й обробка відповіді |
| app/dates.py | дата терміну з цитати |
| app/gateway.py, app/providers/ | звертання до моделі через контракт провайдера |
| app/storage.py | SQLite |
| app/models.py, app/errors.py, app/settings.py, app/telemetry.py | моделі даних, каталог помилок, конфігурація, журнал |
| app/static/ | сторінка |
| tests/ | тести pytest |

## Документація

- [Паспорт проєкту](docs/passport.md), [backlog](docs/backlog.md), [розгортання](docs/deployment.md)
- [Архітектура](docs/architecture.md), [API](docs/api.md), [помилки](docs/errors.md), [записи рішень](docs/adr)
- [Вимірювання](docs/measurements.md), [оцінка ПР15](docs/eval-pr15.md), [пошук схожих](docs/similar.md)
- [Стани екрана](docs/ui-states.md), [надійність і збої](docs/reliability.md), [оцінювання і перевірки](docs/evaluation.md)
- [Набір прикладів](eval/cases.json), [відкладені приклади](eval/deferred.json), [знімок API](docs/openapi.json)
- Усі тести: `pytest` (без мережі); справжня модель: `LIVE_TESTS=1 pytest -m live`
- Сценарії збоїв: `python eval/failures.py` (mock) і `python eval/failures.py --live`; аналіз журналу:
  `python eval/analyze.py`, траса запиту: `python eval/analyze.py --trace <request_id>`
- [Як я використовую AI-інструменти](AI_USAGE.md)
