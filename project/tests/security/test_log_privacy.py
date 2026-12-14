import json
import logging
import re
from pathlib import Path

from app.telemetry import ALLOWED

from conftest import AUTH, wait

CASES = json.loads((Path(__file__).parent.parent / "eval" / "cases.json").read_text(encoding="utf-8"))
FAKE_KEY = "AIzaSyFAKE0123456789abcdefghijklmnop"
BASE = {"ts", "level", "logger", "event", "request_id", "dropped", "exc_type"}


def windows(text: str, size: int = 3) -> list[str]:
    words = re.findall(r"\w+", text)
    return [" ".join(words[i:i + size]) for i in range(len(words) - size + 1)]


def run_all(client, headers=AUTH):
    for case in CASES:
        data = case["input"]
        r = client.post("/api/analyses", headers=headers, json={**data, "posted": data["posted"]})
        if r.status_code == 202:
            wait(client, r.json()["id"], headers=headers)


def read_log(env) -> list[dict]:
    for handler in logging.getLogger().handlers:
        handler.flush()
    text = (env / "logs" / "app.jsonl").read_text(encoding="utf-8")
    return text, [json.loads(line) for line in text.splitlines() if line.strip()]


def test_log_has_no_key_and_no_user_text(make_client, env):
    client = make_client(LLM_API_KEY=FAKE_KEY, MOCK_FAILURE_RATE="0.5", MOCK_FAILURE_KIND="invalid_json")
    run_all(client)
    client.post("/api/analyses", headers={"Authorization": f"Bearer {FAKE_KEY}"}, json={})
    raw, records = read_log(env)
    assert records
    assert FAKE_KEY not in raw
    for case in CASES:
        leaked = [w for w in windows(case["input"]["text"]) if w in raw]
        assert not leaked, (case["id"], leaked[:3])


def test_log_fields_are_whitelisted(make_client, env):
    client = make_client()
    run_all(client)
    logging.getLogger("app.test").info("probe", extra={"payload": {"text": "секретний текст оголошення"},
                                                       "reason": f"key {FAKE_KEY}"})
    raw, records = read_log(env)
    for record in records:
        assert set(record) <= ALLOWED | BASE, set(record) - ALLOWED - BASE
    probe = next(r for r in records if r["event"] == "probe")
    assert probe["dropped"] == ["payload"]
    assert "секретний" not in raw and FAKE_KEY not in raw


def test_one_request_can_be_traced(make_client, env):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="unavailable")
    r = client.post("/api/analyses", headers=AUTH, json={**CASES[0]["input"]})
    request_id = r.headers["X-Request-ID"]
    wait(client, r.json()["id"])
    _, records = read_log(env)
    events = [r["event"] for r in records if r.get("request_id") == request_id]
    for expected in ("http.request", "context.built", "model.call", "analysis.failed"):
        assert expected in events
    assert events.count("model.call") == 2
