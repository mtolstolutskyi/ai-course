import json
import os

from app import settings as config
from app.models import AnalyzeIn
from app.service import Service

from conftest import AUTH, today, wait

TEXT = "Практична робота 7: звіт у форматі docx прикріпити в Classroom до 27.11."


def test_api_request_with_mock_provider(client):
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    assert r.status_code == 202
    body = wait(client, r.json()["id"])
    assert body["status"] == "done"
    assert body["origin"] == "mock"
    card = body["result"]["tasks"][0]
    assert card["work_numbers"] == [7]
    assert card["deadline_quote"] == "до 27.11"
    assert card["deadline_date"].endswith("-11-27")
    assert "report" in card["deliverables"]


def test_service_without_http(env):
    settings = config.reset()
    service = Service(settings)
    payload = AnalyzeIn(subject="db", posted=today(), text=TEXT)
    extraction, origin = service.process("tester", payload, "rid-service")
    assert origin == "mock"
    assert extraction.tasks[0].deadline_date is not None
    assert extraction.tasks[0].days_left is not None
    service.hub.shutdown()
    service.store.close()


def test_provider_failure_becomes_controlled_error(make_client):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="unavailable")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    body = wait(client, r.json()["id"])
    assert body["status"] == "failed"
    assert set(body["error"]) == {"kind", "message", "retryable", "request_id", "retry_after", "fields"}
    assert body["error"]["kind"] == "unavailable"
    assert body["error"]["retryable"] is True
    assert body["error"]["request_id"] == r.headers["X-Request-ID"]


def test_log_has_layers_with_one_request_id(client, env):
    r = client.post("/api/analyses", headers={**AUTH, "X-Request-ID": "trace-0001"},
                    json={"subject": "db", "posted": today(), "text": TEXT})
    wait(client, r.json()["id"])
    lines = [json.loads(line) for line in (env / "logs" / "app.jsonl").read_text(encoding="utf-8").splitlines()]
    layers = {line.get("layer") for line in lines if line.get("request_id") == "trace-0001"}
    assert {"http", "service", "gateway"} <= layers


def test_health_without_key_and_model_call(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["provider"] == "mock"
    assert body["storage"] == "ok"
    assert "key" not in json.dumps(body).lower()


def test_validation_error_format(client):
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": "коротко"})
    assert r.status_code == 422
    assert r.json()["error"]["kind"] == "validation"
    assert r.json()["error"]["fields"][0]["field"] == "text"


def test_unauthorized(client):
    r = client.get("/api/tasks")
    assert r.status_code == 401
    assert r.json()["error"]["kind"] == "unauthorized"


def test_config_requires_key_for_real_provider(env, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "")
    try:
        config.reset()
    except config.ConfigError as exc:
        assert "LLM_API_KEY" in str(exc)
    else:
        raise AssertionError("конфігурація без ключа мала впасти")
