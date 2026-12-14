import pytest

from conftest import AUTH, today

TEXT = "Практична робота 4: звіт прикріпити в Classroom до 28.12, формат pdf."


def calls(client):
    return client.get("/api/health").json()["extra"]["llm"]["budget"]["calls"]


@pytest.mark.parametrize("payload", [
    {"subject": "db", "posted": today(), "text": ""},
    {"subject": "db", "posted": today(), "text": "                         "},
    {"subject": "db", "posted": today(), "text": "ПР4 до 28.12"},
    {"subject": "db", "posted": today(), "text": "а" * 4001},
    {"subject": "db", "posted": "2099-12-01", "text": TEXT},
    {"subject": "db", "posted": "2020-01-01", "text": TEXT},
    {"subject": "db", "posted": "31.12.2026", "text": TEXT},
    {"subject": "", "posted": today(), "text": TEXT},
    {"subject": "db", "posted": today(), "text": ["список", "замість", "рядка"]},
    {"subject": "db", "posted": today(), "text": {"$ne": ""}},
])
def test_bad_input_rejected_before_model(make_client, payload):
    client = make_client(LLM_PROVIDER="recorded", RECORD_MODE="replay")
    r = client.post("/api/analyses", headers=AUTH, json=payload)
    assert r.status_code == 422 and r.json()["error"]["kind"] == "validation"
    assert calls(client) == 0
    assert client.get("/api/analyses", headers=AUTH).json() == []


def test_unknown_subject_rejected_before_model(make_client):
    client = make_client(LLM_PROVIDER="recorded", RECORD_MODE="replay")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "chemistry", "posted": today(), "text": TEXT})
    assert r.status_code == 422
    assert calls(client) == 0


@pytest.mark.parametrize("body, content_type, status", [
    (b"\xff\xfe\x00broken", "application/json", 400),
    (b'{"subject": "db", "posted": "' + today().encode() + b'", "text": "' + TEXT.encode() + b'"', "application/json", 422),
    (b"subject=db&text=x", "application/x-www-form-urlencoded", 422),
    (b"%PDF-1.4 binary", "application/pdf", 422),
])
def test_broken_or_wrong_type_body_rejected(make_client, body, content_type, status):
    client = make_client(LLM_PROVIDER="recorded", RECORD_MODE="replay")
    r = client.post("/api/analyses", headers={**AUTH, "Content-Type": content_type}, content=body)
    assert r.status_code == status
    assert r.json()["error"]["kind"] in ("validation", "bad_request")
    assert calls(client) == 0


def test_too_large_body_rejected(make_client):
    client = make_client(LLM_PROVIDER="recorded", RECORD_MODE="replay")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": "x" * 200_000})
    assert r.status_code == 422
    assert calls(client) == 0


@pytest.mark.parametrize("path, method", [
    ("/api/analyses/does-not-exist", "get"),
    ("/api/analyses/does-not-exist/events", "get"),
    ("/api/analyses/does-not-exist/cancel", "post"),
])
def test_unknown_id(client, path, method):
    r = getattr(client, method)(path, headers=AUTH)
    assert r.status_code == 404 and r.json()["error"]["kind"] == "not_found"


def test_confirm_unknown_analysis(client):
    r = client.post("/api/tasks", headers={**AUTH, "Idempotency-Key": "k"},
                    json={"analysis_id": "does-not-exist", "card": 0})
    assert r.status_code == 404
