import argparse
import datetime
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import settings as config
from app import telemetry
from app.main import create_app
from app.service import Service

TOKEN = "scenario-token-1"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
TEXT = "Нагадую: ПР5 і ПР6 треба здати до п'ятниці, посилання на репозиторій кидайте в коментар до завдання."
OTHER = "Лабораторну 8 з мереж показуєте особисто на парі до 19.12, звіт прикріпіть у Classroom."

BASE = {"LLM_PROVIDER": "mock", "EMBED_PROVIDER": "mock", "MOCK_DELAY_MS": "50", "MOCK_FAILURE_RATE": "0",
        "MOCK_FAILURE_KIND": "none", "EMBED_FAIL": "0", "LLM_FALLBACK_MODELS": "", "DEGRADED_RULES": "0",
        "AI_ENABLED": "1", "USER_RATE_PER_MIN": "100", "LLM_TIMEOUT_S": "12", "REQUEST_TIMEOUT_S": "25",
        "BREAKER_THRESHOLD": "3", "CACHE_TTL_S": "604800", "ACCESS_TOKENS": f"tester:{TOKEN}",
        "BUDGET_DAILY_USD": "0.20", "LLM_MAX_CONCURRENCY": "2"}

MOCK = [
    {"id": "m-timeout", "row": "модель: не відповідає",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "timeout", "LLM_TIMEOUT_S": "1", "REQUEST_TIMEOUT_S": "3"}},
    {"id": "m-429", "row": "модель: 429 за хвилину",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "rate_limit"}},
    {"id": "m-429-flaky", "row": "модель: 429 часом, повтор рятує",
     "env": {"MOCK_FAILURE_RATE": "0.4", "MOCK_FAILURE_KIND": "rate_limit"}, "repeat": 10},
    {"id": "m-429-day", "row": "модель: денний ліміт, запасна модель",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "rate_limit_day", "LLM_FALLBACK_MODELS": "spare"}},
    {"id": "m-5xx", "row": "модель: 503, усі сходинки вимкнено",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "unavailable"}},
    {"id": "m-5xx-rules", "row": "модель: 503, розбір правилами",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "unavailable", "DEGRADED_RULES": "1"}},
    {"id": "m-breaker", "row": "модель: довга недоступність, запобіжник",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "unavailable", "BREAKER_THRESHOLD": "3"}, "repeat": 3},
    {"id": "m-auth", "row": "модель: невірний ключ",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "auth", "DEGRADED_RULES": "1"}},
    {"id": "m-bad", "row": "модель: запит відхилено",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "bad_request"}},
    {"id": "m-invalid", "row": "модель: невалідна відповідь",
     "env": {"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "invalid_json"}},
    {"id": "m-budget", "row": "бюджет вичерпано",
     "env": {"LLM_PROVIDER": "recorded", "RECORD_MODE": "replay", "BUDGET_DAILY_USD": "0.0000001"}},
    {"id": "m-busy", "row": "одночасність: усі місця зайнято",
     "env": {"LLM_MAX_CONCURRENCY": "1", "CONCURRENCY_WAIT_S": "0.2"}, "hold_slot": True},
    {"id": "m-user", "row": "ліміт на користувача",
     "env": {"USER_RATE_PER_MIN": "2"}, "repeat": 3},
    {"id": "m-off", "row": "вимикач AI",
     "env": {"AI_ENABLED": "0", "DEGRADED_RULES": "1"}},
    {"id": "m-embed", "row": "компонент ембедінгів недоступний",
     "env": {"EMBED_FAIL": "1"}},
    {"id": "m-embed-slow", "row": "компонент ембедінгів не відповідає",
     "env": {"EMBED_FAIL": "1", "EMBED_FAIL_KIND": "timeout", "EMBED_TIMEOUT_S": "1"}},
    {"id": "m-cache", "row": "кеш: повтор того самого тексту",
     "env": {}, "repeat": 3, "fresh_last": True},
    {"id": "m-restart", "row": "перезапуск сервера під час розбору",
     "env": {}, "restart": True},
    {"id": "m-recorded", "row": "немає записаної відповіді",
     "env": {"LLM_PROVIDER": "recorded", "RECORD_MODE": "replay"}},
    {"id": "m-db", "row": "SQLite недоступна під час роботи",
     "env": {}, "break_db": True},
    {"id": "m-budget-file", "row": "файл бюджету пошкоджено",
     "env": {"BUDGET_DAILY_USD": "0.01"}, "corrupt_budget": True},
    {"id": "m-logfile", "row": "файл журналу недоступний",
     "env": {}, "log_file": "README.md/app.jsonl"},
]

LIVE = [
    {"id": "l-ok", "row": "модель: звичайний виклик", "env": {}},
    {"id": "l-timeout", "row": "модель: таймаут спроби",
     "env": {"LLM_TIMEOUT_S": "0.4", "REQUEST_TIMEOUT_S": "2", "LLM_FALLBACK_MODELS": ""}},
    {"id": "l-fallback", "row": "модель: відхилено, запасна модель",
     "env": {"LLM_MODEL": "gemini-no-such-model"}},
    {"id": "l-unavailable", "row": "модель: немає з'єднання, правила",
     "env": {"LLM_BASE_URL": "http://127.0.0.1:9/v1/", "LLM_FALLBACK_MODELS": "", "DEGRADED_RULES": "1"}},
    {"id": "l-breaker", "row": "модель: немає з'єднання, запобіжник",
     "env": {"LLM_BASE_URL": "http://127.0.0.1:9/v1/", "LLM_FALLBACK_MODELS": "", "BREAKER_THRESHOLD": "3"},
     "repeat": 3},
    {"id": "l-auth", "row": "модель: невірний ключ",
     "env": {"LLM_API_KEY": "AIzaSyInvalidKeyForScenario000000000000", "LLM_FALLBACK_MODELS": ""}},
    {"id": "l-embed", "row": "ембедінги: модель не існує",
     "env": {"EMBED_PROVIDER": "openai", "EMBED_MODEL": "no-such-embedding"}},
    {"id": "l-cache", "row": "кеш на справжній моделі", "env": {}, "repeat": 2},
]


def make(env: dict, log_file: Path, db: Path) -> TestClient:
    for key in {k for s in MOCK + LIVE for k in s["env"]} - set(env):
        os.environ.pop(key, None)
    for key, value in env.items():
        os.environ[key] = value
    os.environ["LOG_FILE"] = str(log_file)
    os.environ["DB_PATH"] = str(db)
    os.environ["BUDGET_FILE"] = str(db.with_suffix(".budget.json"))
    settings = config.reset()
    telemetry.setup(settings.log_file, console=False)
    return TestClient(create_app(Service(settings)), raise_server_exceptions=False)


def wait(client: TestClient, analysis_id: str, limit: float = 60) -> dict:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        body = client.get(f"/api/analyses/{analysis_id}", headers=AUTH).json()
        if body["status"] in ("done", "failed", "cancelled"):
            return body
        time.sleep(0.05)
    return body


def events(log_file: Path, request_id: str | None) -> list[str]:
    out = []
    if not log_file.exists():
        return out
    for line in log_file.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if request_id is None and record["event"] == "analysis.interrupted":
            out.append(f"analysis.interrupted:{record.get('count')}")
        if request_id is None or record.get("request_id") != request_id:
            continue
        name = record["event"]
        if name in ("model.call", "similar.embed"):
            name += f":{record.get('status')}" + (f":{record['kind']}" if record.get("kind") else "")
        if name == "breaker.change":
            name += f":{record.get('breaker')}"
        if name in ("http.request", "analysis.stage", "context.built"):
            continue
        out.append(name)
    return out


def seen(body: dict) -> str:
    if body.get("error"):
        e = body["error"]
        return f"помилка {e['kind']}: {e['message']}" + (f" (повтор через {e['retry_after']} с)" if e.get("retry_after") else "")
    if body.get("status") == "done":
        warn = body["result"]["warnings"]
        return f"картки, походження {body['origin']}" + (f"; {warn[0][:70]}" if warn else "")
    return body.get("status", "?")


def run(scenario: dict, base: dict, folder: Path) -> dict:
    log_file = folder / f"{scenario['id']}.jsonl"
    db = folder / f"{scenario['id']}.db"
    for path in (log_file, db, db.with_suffix(".budget.json")):
        if path.exists():
            path.unlink()
    random.seed(scenario["id"])
    if scenario.get("corrupt_budget"):
        db.with_suffix(".budget.json").write_text("{\"day\": \"" + datetime.date.today().isoformat()
                                                  + "\", \"spent\": 5", encoding="utf-8")
    target_log = ROOT / scenario["log_file"] if scenario.get("log_file") else log_file
    client = make({**base, **scenario["env"]}, target_log, db)
    service = client.app.state.service
    if scenario.get("break_db"):
        service.store.close()
    if scenario.get("hold_slot"):
        service.gateway.slots.acquire()
    steps = []
    repeat = scenario.get("repeat", 1)
    for i in range(repeat):
        fresh = scenario.get("fresh_last") and i == repeat - 1 and repeat > 1
        text = TEXT if scenario["id"] not in ("m-429-flaky",) else f"{TEXT} Варіант {i}."
        started = time.monotonic()
        r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": datetime.date.today().isoformat(),
                                                             "text": text, "fresh": bool(fresh)})
        request_id = r.headers.get("X-Request-ID")
        if r.status_code != 202:
            body = {"status": "rejected", "error": r.json()["error"]}
            if scenario.get("break_db"):
                body["error"]["message"] += f" (health storage: {client.get('/api/health').json()['storage']})"
        else:
            body = wait(client, r.json()["id"])
        steps.append({"http": r.status_code, "status": body.get("status"), "origin": body.get("origin"),
                      "kind": (body.get("error") or {}).get("kind"), "seen": seen(body),
                      "seconds": round(time.monotonic() - started, 2), "request_id": request_id,
                      "log": events(log_file, request_id)})
    if scenario.get("restart"):
        row, _ = service.store.create_analysis("tester", "restart-rid", "db", datetime.date.today().isoformat(),
                                               TEXT, None)
        service.store.update_analysis(row["id"], status="running", stage="extract")
        client = make({**base, **scenario["env"]}, log_file, db)
        body = client.get(f"/api/analyses/{row['id']}", headers=AUTH).json()
        steps.append({"http": 200, "status": body["status"], "origin": None, "kind": body["error"]["kind"],
                      "seen": seen(body), "seconds": 0, "request_id": "restart-rid", "log": events(log_file, None)})
    if scenario.get("break_db"):
        client.app.state.service.hub.shutdown()
        return {"id": scenario["id"], "row": scenario["row"], "env": scenario["env"], "steps": steps,
                "health": {"status": "n/a", "breaker": "closed", "similar": "ok"}}
    health = client.get("/api/health").json()
    route = health["extra"]["llm"]["routes"][0]
    client.app.state.service.hub.shutdown()
    return {"id": scenario["id"], "row": scenario["row"], "env": scenario["env"], "steps": steps,
            "health": {"status": health["status"], "breaker": route["breaker"],
                       "similar": health["extra"]["similar"]["state"]}}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--only")
    args = parser.parse_args()
    folder = ROOT / "logs" / "failures"
    folder.mkdir(parents=True, exist_ok=True)
    base = dict(BASE)
    scenarios = MOCK
    if args.live:
        from dotenv import dotenv_values
        real = dotenv_values(ROOT / ".env")
        base.update({"LLM_PROVIDER": "openai", "LLM_API_KEY": real["LLM_API_KEY"], "EMBED_PROVIDER": "openai",
                     "LLM_MODEL": real.get("LLM_MODEL", "gemini-3.5-flash-lite"),
                     "LLM_BASE_URL": real["LLM_BASE_URL"], "LLM_FALLBACK_MODELS": "gemini-flash-lite-latest"})
        scenarios = LIVE
    if args.only:
        scenarios = [s for s in scenarios if s["id"] in args.only.split(",")]
    results = []
    for scenario in scenarios:
        result = run(scenario, base, folder)
        results.append(result)
        print(f"{result['id']}  {result['row']}  health {result['health']}")
        for step in result["steps"]:
            print(f"   {step['http']} {step['status']:<9} {step['seconds']:>5} с  {step['seen'][:100]}")
            print(f"      {' > '.join(step['log'])}")
    out = ROOT / "eval" / "runs" / ("failures-live.json" if args.live else "failures-mock.json")
    if args.only and out.exists():
        fresh = {r["id"]: r for r in results}
        previous = json.loads(out.read_text(encoding="utf-8"))
        results = [fresh.pop(r["id"], r) for r in previous] + list(fresh.values())
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("збережено", out.relative_to(ROOT))


if __name__ == "__main__":
    main()
