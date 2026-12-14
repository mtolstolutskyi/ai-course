# Розбірник оголошень про завдання

Індивідуальний проєкт з курсу «Розробка застосунків зі штучним інтелектом».
Толстолуцький Михайло, КН-41Ф.

Студент вставляє текст оголошення викладача (пост у Classroom, повідомлення старости, лист) і отримує
картки задач: яка робота, до якого числа, що саме здати. Перед додаванням у план застосунок показує, чи така
задача вже є, і студент сам підтверджує збереження.

## Швидкий запуск без ключа

Потрібен Python 3.12.

```
cd project
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env
.venv\Scripts\python -m app
```

Відкрити http://127.0.0.1:8000, у поле «Токен доступу» ввести токен з `ACCESS_TOKENS` у `.env`
(у зразку `demo-token-123`). У режимі `LLM_PROVIDER=mock` модель не викликається: підставний провайдер
розбирає текст простими правилами.

Тести: `.venv\Scripts\python -m pytest`.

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

- [Паспорт проєкту](docs/passport.md), [backlog](docs/backlog.md)
- [Архітектура](docs/architecture.md), [API](docs/api.md), [помилки](docs/errors.md), [записи рішень](docs/adr)
- [Початковий набір прикладів](eval/cases.json)
- [Як я використовую AI-інструменти](AI_USAGE.md)
