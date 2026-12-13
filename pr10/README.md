# ПР10. Надійний AI-сервіс: помічник оператора

Оператор обирає звернення з уже встановленими фактами, а модель складає чернетку відповіді. Чернетка генерується у фоні, приходить фрагментами через server-sent events, її можна скасувати, замовити ще раз і відредагувати. Між сторінкою і моделлю стоять обмеження частоти, фонова задача і шлюз із таймаутами, повторами, обмеженням одночасності й запасним варіантом.

Перед запуском скопіювати `.env.example` у `.env` і вписати ключ з Google AI Studio. Без ключа працює підставний провайдер: `LLM_PROVIDER=mock`.

```
pip install -r requirements.txt
uvicorn app.main:app
```

- `app/providers/base.py` - контракт: `Request`, `Chunk`, `Result`, `ProviderError` з видом збою
- `app/providers/openai_compat.py` - єдиний модуль, що імпортує SDK `openai`; винятки SDK зводяться до `ProviderError`, `max_retries=0`
- `app/providers/mock.py` - підставний провайдер: текст із `reply_example`, затримки, збої за `MOCK_FAILURE_*` і `MOCK_FAIL_FIRST`
- `app/gateway.py` - таймаути на спробу, бездіяльність і весь запит, повтори з паузою і випадковою часткою, `retry_after`, `LLM_MAX_CONCURRENT`, запасний варіант
- `app/jobs.py` - фонова чернетка в окремому потоці, події, скасування (скасована чернетка не стає done), прибирання старих чернеток
- `app/limits.py` - ковзне вікно на клієнта, 429 і `Retry-After`
- `app/drafting.py` - інструкція, запит до моделі і перевірка чернетки (номер заявки, числа поза фактами, довжина)
- `app/main.py` - FastAPI, єдиний формат помилок `{"error": {kind, message, retryable, request_id}}`, `X-Request-ID`
- `eval/run_scenarios.py` - сценарії стійкості, результати в `eval/scenarios.json`, висновки в `eval/findings.md`
