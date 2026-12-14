import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app.errors import CATALOG
from app.models import Analysis, ErrorBody, Task, UiConfig

from conftest import AUTH, today, wait

TEXT = "ПР5 і ПР6 треба здати до п'ятниці, посилання на репозиторій кидайте в коментар до завдання."
OTHER = {"Authorization": "Bearer other-token-456"}
SNAPSHOT = Path(__file__).parents[2] / "docs" / "openapi.json"


def analyze(client, text=TEXT, headers=AUTH, key=None):
    extra = {"Idempotency-Key": key} if key else {}
    return client.post("/api/analyses", headers={**headers, **extra},
                       json={"subject": "db", "posted": today(), "text": text})


def done_analysis(client):
    r = analyze(client)
    return wait(client, r.json()["id"])


def confirm(client, analysis_id, card=0, key="k-1", headers=AUTH, **extra):
    return client.post("/api/tasks", headers={**headers, "Idempotency-Key": key},
                       json={"analysis_id": analysis_id, "card": card, **extra})


def assert_error(response, status, kind):
    assert response.status_code == status
    body = ErrorBody.model_validate(response.json())
    assert body.error.kind == kind
    assert body.error.message
    assert body.error.retryable == CATALOG[kind].retryable
    assert body.error.request_id == response.headers["X-Request-ID"]
    return body.error


def test_health_shape(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert {"status", "version", "provider", "model", "mode", "prompt_version", "storage", "extra", "uptime_s"} <= set(body)
    assert body["status"] in ("ok", "degraded")
    assert {"llm", "similar"} <= set(body["extra"])


def test_ui_config_shape(client):
    r = client.get("/api/ui-config", headers=AUTH)
    config = UiConfig.model_validate(r.json())
    assert config.text_min == 20 and config.text_max == 4000
    assert {s.id for s in config.subjects} >= {"db", "ai"}


def test_create_analysis_is_long_operation(client):
    r = analyze(client)
    assert r.status_code == 202
    started = Analysis.model_validate(r.json())
    assert started.status in ("queued", "running", "done")
    assert r.headers["X-Request-ID"]
    final = Analysis.model_validate(wait(client, started.id))
    assert final.status == "done" and final.result is not None and final.error is None


def test_events_stream_ends_with_result(client):
    body = done_analysis(client)
    r = client.get(f"/api/analyses/{body['id']}/events", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "event: result" in r.text
    data = json.loads(r.text.split("event: result\ndata: ")[1].split("\n")[0])
    assert Analysis.model_validate(data).status == "done"


def test_list_analyses_shape(client):
    done_analysis(client)
    r = client.get("/api/analyses", headers=AUTH)
    assert r.status_code == 200
    items = r.json()
    assert isinstance(items, list) and items
    assert {"id", "status", "subject", "created_at"} <= set(items[0])


def test_cancel_finished_analysis(client):
    body = done_analysis(client)
    r = client.post(f"/api/analyses/{body['id']}/cancel", headers=AUTH)
    assert r.status_code in (200, 409)
    if r.status_code == 409:
        assert_error(r, 409, "conflict")
    else:
        Analysis.model_validate(r.json())


def test_confirm_list_and_patch_task_shapes(client):
    body = done_analysis(client)
    created = confirm(client, body["id"])
    assert created.status_code == 201
    task = Task.model_validate(created.json())
    listed = TypeAdapter(list[Task]).validate_python(client.get("/api/tasks", headers=AUTH).json())
    assert [t.id for t in listed] == [task.id]
    patched = client.patch(f"/api/tasks/{task.id}", headers=AUTH, json={"done": True})
    assert Task.model_validate(patched.json()).done is True


def test_idempotent_repeat_returns_same_task(client):
    body = done_analysis(client)
    first = confirm(client, body["id"], key="same")
    second = confirm(client, body["id"], key="same")
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get("/api/tasks", headers=AUTH).json()) == 1


def test_idempotent_analysis_repeat(client):
    first = analyze(client, key="a-1")
    second = analyze(client, key="a-1")
    assert first.json()["id"] == second.json()["id"]


@pytest.mark.parametrize("payload, field", [
    ({"subject": "db", "posted": "2026-12-01", "text": "коротко"}, "text"),
    ({"subject": "db", "posted": "2026-12-01", "text": "x" * 4001}, "text"),
    ({"subject": "DB!", "posted": "2026-12-01", "text": TEXT}, "subject"),
    ({"subject": "db", "posted": "2099-01-01", "text": TEXT}, "posted"),
    ({"subject": "db", "posted": "не дата", "text": TEXT}, "posted"),
    ({"subject": "db", "posted": "2026-12-01", "text": TEXT, "admin": True}, "admin"),
    ({"subject": "db", "posted": "2026-12-01"}, "text"),
])
def test_analysis_input_schema_422(client, payload, field):
    error = assert_error(client.post("/api/analyses", headers=AUTH, json=payload), 422, "validation")
    assert any(field in f["field"] for f in error.fields)


@pytest.mark.parametrize("payload", [
    {"analysis_id": "x", "card": 0},
    {"analysis_id": "abc", "card": 9},
    {"analysis_id": "abc", "card": 0, "edits": {"deliverables": ["money"]}},
    {"analysis_id": "abc", "card": 0, "owner": "other"},
])
def test_confirm_input_schema_422(client, payload):
    r = client.post("/api/tasks", headers={**AUTH, "Idempotency-Key": "k"}, json=payload)
    assert_error(r, 422, "validation")


def test_patch_input_schema_422(client):
    assert_error(client.patch("/api/tasks/abc", headers=AUTH, json={"done": "так"}), 422, "validation")
    assert_error(client.patch("/api/tasks/abc", headers=AUTH, json={"done": True, "title": "x"}), 422, "validation")


def test_error_statuses_and_format(client):
    assert_error(client.get("/api/tasks"), 401, "unauthorized")
    assert_error(client.get("/api/tasks", headers={"Authorization": "Bearer wrong"}), 401, "unauthorized")
    assert_error(client.get("/api/analyses/nope", headers=AUTH), 404, "not_found")
    assert_error(client.get("/api/unknown", headers=AUTH), 404, "not_found")
    assert_error(client.patch("/api/tasks/nope", headers=AUTH, json={"done": True}), 404, "not_found")
    assert_error(client.post("/api/tasks", headers=AUTH, json={"analysis_id": "abc", "card": 0}), 400, "bad_request")


def test_foreign_resources_rejected(client):
    body = done_analysis(client)
    task = confirm(client, body["id"]).json()
    assert_error(client.get(f"/api/analyses/{body['id']}", headers=OTHER), 404, "not_found")
    assert_error(client.get(f"/api/analyses/{body['id']}/events", headers=OTHER), 404, "not_found")
    assert_error(client.post(f"/api/analyses/{body['id']}/cancel", headers=OTHER), 404, "not_found")
    assert_error(confirm(client, body["id"], key="o-1", headers=OTHER), 404, "not_found")
    assert_error(client.patch(f"/api/tasks/{task['id']}", headers=OTHER, json={"done": True}), 404, "not_found")
    assert client.get("/api/tasks", headers=OTHER).json() == []
    assert client.get("/api/analyses", headers=OTHER).json() == []


def test_action_without_proposal_rejected(client):
    body = done_analysis(client)
    cards = len(body["result"]["tasks"])
    assert_error(confirm(client, body["id"], card=cards, key="c-1"), 422, "validation")
    assert_error(confirm(client, body["id"], key="c-2", replace_task_id="not-proposed"), 404, "not_found")
    assert client.get("/api/tasks", headers=AUTH).json() == []


def test_confirm_before_done_is_conflict(make_client):
    client = make_client(MOCK_DELAY_MS="1500")
    r = analyze(client)
    assert_error(confirm(client, r.json()["id"]), 409, "conflict")


def test_openapi_matches_snapshot(client):
    current = client.app.openapi()
    saved = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert current == saved, "контракт змінився: оновіть docs/openapi.json окремим комітом"
