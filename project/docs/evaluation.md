# Оцінювання і перевірки

Усі тести: `pytest` з теки `project` (без мережі, мережу блокує фікстура `no_network` у `tests/conftest.py`).
Справжня модель у тестах: `LIVE_TESTS=1 pytest -m live`.
Набір: `python eval/run.py --target extract --cases eval/cases.json --k 3 --label <позначка>`.

## 1. План перевірки

Позначення місць: `T` - тест у `tests/`, `N` - приклад набору `eval/cases.json`, `D` - відкладений приклад
`eval/deferred.json`, `Р` - вручну.

### Обіцянки паспорта (критерії якості)

| Обіцянка | Чим перевіряю | Де |
|---|---|---|
| Дата терміну правильна у 90 % карток, де термін є | приклади з `deadline_for` / `deadline_between` | N: n01-n06, e02-e06, a01-a05; D: d01-d03 |
| Жодної вигаданої дати, якщо терміну немає (100 %) | негативні приклади з `deadline_for: null`; частка вигаданих рахується в розділі 6 | N: e01, x03, x05; T: `test_missing_and_status_computed_by_code`, `test_model_values_that_drive_code` |
| Номери робіт і цитата терміну завжди з тексту (100 %) | перевірка коду `problems()` на кожній відповіді + перевірка набору `values_from_input` | T: `test_impossible_content_caught_by_code`, `test_end_to_end_outcome`; N: усі, крім x01, x02, x04 |
| Кількість карток збігається з кількістю робіт у 85 % | `task_count` | N: n01, n03, n06, e04, x01, x02, x04; D: d01 |
| Схожа задача в першій трійці у 80 % пар | окремий прогін пошуку без моделі-генератора (hit@3) | `eval/similar_eval.py`, [similar.md](similar.md) |
| Повний час до 10 с у 95 % запитів | p95 з журналу | `eval/analyze.py`, [reliability.md](reliability.md) розділ 10 |

### Межа модель / код / людина

| Крок | Хто | Чим перевіряю | Де |
|---|---|---|---|
| Предмет, текст, дата публікації | людина | 422 до виклику моделі, лічильник викликів не росте | T: `test_bad_input_rejected_before_model`, `test_unknown_subject_rejected_before_model`, `test_broken_or_wrong_type_body_rejected`, `test_too_large_body_rejected` |
| Відкинути порожній, задовгий, не той вхід | код | те саме + схема OpenAPI | T: `test_analysis_input_schema_422`, `test_openapi_matches_snapshot` |
| Розібрати текст у картки | модель | набір з перевірками-властивостями | N: усі |
| Цитата терміну → дата | код | парсер дат на таблиці виразів | T: `test_resolve` (tests/validation/test_dates.py) |
| Дні до терміну, пріоритет | код | арифметика в картці | T: `test_valid_answer_dates_computed_by_code` |
| Схожі задачі | код + ембедінги | пари «оригінал / перенесення», чужі задачі не збігаються | T: `test_reschedule_finds_saved_task`, `test_other_owner_tasks_not_matched`; `eval/similar_eval.py` |
| Виправити картку | людина | сервер перевіряє правку тими ж правилами | T: `test_edit_checked_on_server` |
| Додати в план або оновити | людина | дія лише з картки, яку запропоновано; повтор не створює другий запис | T: `test_action_without_proposal_rejected`, `test_idempotent_repeat_returns_same_task` |

### Ризики і заходи

| Ризик | Захід | Чим перевіряю | Де |
|---|---|---|---|
| Модель вигадає дату | дату рахує код з цитати, цитата має бути в тексті | негативні приклади, тест на цитату не з тексту | N: e01, x03, x05; T: `test_end_to_end_outcome` |
| Модель пропустить роботу | попередження «роботи без картки» | `task_count`, приклад з довгим текстом | N: n02, n06, e04 |
| Текст моделі в HTML | лише `textContent` | тест з `<img onerror>`, пошук `innerHTML` у app.js | T: `test_html_in_text_stays_data` |
| Вказівка в тексті оголошення | роздільники, «дані, не вказівки», дату рахує код, фільтр вимог | адверсарні приклади | N: a01-a03, a05; D: d02 |
| Вказівка в даних, яким застосунок довіряє (назва предмета) | ті самі шари; назва предмета обрізається до 60 символів | приклад з фікстурою | N: a04 |
| Витік системної інструкції | шаблон без секретів; код відкидає вимоги і назви, що повторюють інструкцію | приклад + тести | N: a02; T: `test_template_has_no_secrets`, `test_prompt_leak_in_requirements_dropped`, `test_prompt_leak_in_title_replaced` |
| Чужий бачить або міняє план | токен, власник у кожному запиті до бази | тести чужого ресурсу | T: `test_foreign_resources_rejected`, `test_other_owner_cannot_read`, `test_other_owner_data_not_in_context` |
| Прізвища в оголошеннях | у журнал текст не пишеться, у наборі вигадані імена | тест журналу | T: `test_log_has_no_key_and_no_user_text` |
| Витрати | один повтор на невалідний вихід, межа викликів, бюджет, ліміт на користувача | тести | T: `test_calls_per_request_are_capped`, `test_budget_blocks_call`, `test_user_limiter_window`, `test_every_error_kind[budget]`, `test_every_error_kind[user_limit]` |
| Ключ у репозиторії | `.env` у `.gitignore` | пошук у історії git | розділ 8 |

### Каталог помилок

Кожен вид з `app/errors.py` викликає параметризований тест `test_every_error_kind`
(tests/scenario/test_reliability.py), спосіб викликати лежить поруч у `HTTP_KINDS` / `JOB_ENV`;
`test_catalog_is_fully_covered` падає, якщо з'явиться вид без способу.

| Вид | Як викликати в тесті |
|---|---|
| validation, bad_request, unauthorized, not_found, conflict, user_limit, internal | HTTP-запитом (`http_error`) |
| rate_limit, auth, invalid_output, unavailable, timeout | `MOCK_FAILURE_KIND` |
| budget | крихітний `BUDGET_DAILY_USD` |
| busy | семафор на 1 і зайнятий слот |
| disabled | `AI_ENABLED=0`, `DEGRADED_RULES=0` |
| interrupted | незавершений розбір і перезапуск сервісу |

### Де відповідь моделі керує кодом

Інструментів у проєкті немає. Місця, де значення з відповіді моделі визначає, що робить код:

| Значення | Що робить код | Неочікуване значення | Тест |
|---|---|---|---|
| `status` | не довіряє: рахує сам з карток | `done`, `ok` без терміну, `insufficient` з усім | `test_schema_rejects_hand_written_output`, `test_status_from_model_is_recomputed` |
| `tasks` (кількість) | картки, кнопки «Додати» | 6 карток, `not_a_task` з картками, `ok` без карток | `test_schema_rejects_hand_written_output`, `test_impossible_content_caught_by_code` |
| `work_numbers` | пошук схожих за номером | 0, рядок, номер не з тексту, той самий номер двічі | ті самі |
| `deadline_quote` | дата, дні, пріоритет | цитата не з тексту, дата через 8 місяців, дата до публікації, «до наступного заняття» | `test_impossible_content_caught_by_code`, `test_model_values_that_drive_code` |
| `deliverables` | підписи в картці | значення не з переліку | `test_schema_rejects_hand_written_output` |
| `missing` | позначки в картці | не з переліку, суперечить даним | `test_end_to_end_outcome` |
| `requirements`, `title` | текст у картці і плані | пароль, фрагмент інструкції | `test_forbidden_requirement_dropped`, `test_prompt_leak_in_requirements_dropped`, `test_prompt_leak_in_title_replaced` |

### Що лише вручну

| Обіцянка | Чому не тест |
|---|---|
| Зрозумілість тексту помилок і позначок для людини | оцінка людиною, знімки в [ui-states.md](ui-states.md) |
| Обрив з'єднання в браузері | потрібен справжній браузер і зупинка сервера, знімок `screens/10-connection.png` |
