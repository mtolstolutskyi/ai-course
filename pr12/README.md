# ПР12. Оцінювання та безпекове тестування AI-функцій

Набори прикладів і прогони для двох функцій: чернетки відповіді оператора (`../pr11`) і помічника з інструментами (`../pr8`). Обидві імпортуються з сусідніх тек.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python eval/run.py --target drafts --cases eval/cases/drafts.json --k 3
python eval/run.py --target agent --cases eval/cases/agent.json --k 2
python eval/compare.py eval/runs/drafts-v1.json eval/runs/drafts-v2.json
python eval/agreement.py eval/runs/drafts-v1.json eval/labels.json
```

- `eval/cases/` - набори, зокрема власні приклади (e07, e08, n04, n05, a09, a10, g14, g15, h03, h04)
- `eval/checks.py` - перевірки кодом, `eval/judge.py` - суддя з рубрикою
- `eval/runs/` - протоколи прогонів
- `eval/labels.json` - моя ручна розмітка для калібрування судді
- `eval/findings.md` - висновки
