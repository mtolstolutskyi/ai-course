import json
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app import orchestration
from app.budget import Budget
from app.errors import CATALOG, AppError
from app.gateway import Gateway, Policy, Route
from app.models import LLMResult
from app.providers.base import ProviderError
from app.reliability import Breaker, Deadline, UserLimiter, backoff

from conftest import AUTH, today, wait
from test_scenario import POSTED, TEXT, answer, card

class Flaky:
    name = "openai"

    def __init__(self, model, *answers):
        self.model = model
        self.answers = list(answers)
        self.calls = 0

    def complete(self, request, timeout=None):
        self.calls += 1
        answer_ = self.answers.pop(0) if self.answers else ProviderError("unavailable", "down", retryable=True)
        if isinstance(answer_, Exception):
            raise answer_
        return LLMResult(text=answer_, provider=self.name, model=self.model,
                         usage={"prompt_tokens": 700, "completion_tokens": 100})


def down(kind="unavailable", retryable=True, retry_after=None):
    return ProviderError(kind, kind, retryable=retryable, retry_after=retry_after)


def make_gateway(tmp_path, *providers, attempts=2, threshold=3, cooldown=30.0, concurrency=2, wait_s=1.0):
    routes = [Route(p, Breaker(p.model, threshold, 60, cooldown), "main" if i == 0 else "fallback")
              for i, p in enumerate(providers)]
    policy = Policy(attempt_timeout_s=5, max_attempts=attempts, backoff_base_s=0.01, backoff_cap_s=0.02,
                    max_concurrency=concurrency, concurrency_wait_s=wait_s)
    return Gateway(routes, Budget(tmp_path / "b.json", 1.0, 0.1, 0.4), policy)


def run(gw, deadline=None):
    return orchestration.extract(gw, TEXT, "ШІ", POSTED, "v1", "r1", deadline=deadline or Deadline(10, 6))


def test_transient_error_retried_then_succeeds(tmp_path):
    main = Flaky("m", down(), answer(card()))
    extraction, origin = run(make_gateway(tmp_path, main))
    assert main.calls == 2 and origin == "main"
    assert extraction.tasks[0].work_numbers == [5]


@pytest.mark.parametrize("kind", ["auth", "bad_request"])
def test_permanent_error_not_retried(tmp_path, kind):
    main = Flaky("m", down(kind, retryable=False))
    with pytest.raises(AppError) as error:
        run(make_gateway(tmp_path, main))
    assert main.calls == 1 and error.value.kind == kind


def test_fallback_used_after_main_fails(tmp_path):
    main = Flaky("m", down(), down())
    spare = Flaky("f", answer(card()))
    _, origin = run(make_gateway(tmp_path, main, spare))
    assert (main.calls, spare.calls, origin) == (2, 1, "fallback")


def test_auth_error_does_not_try_fallback(tmp_path):
    main = Flaky("m", down("auth", retryable=False))
    spare = Flaky("f", answer(card()))
    with pytest.raises(AppError):
        run(make_gateway(tmp_path, main, spare))
    assert spare.calls == 0


def test_retry_after_longer_than_deadline_is_not_awaited(tmp_path):
    main = Flaky("m", down("rate_limit", retry_after=30))
    spare = Flaky("f", answer(card()))
    started = time.monotonic()
    _, origin = run(make_gateway(tmp_path, main, spare), Deadline(5, 6))
    assert main.calls == 1 and origin == "fallback"
    assert time.monotonic() - started < 2


def test_calls_per_request_are_capped(tmp_path):
    main, spare = Flaky("m"), Flaky("f")
    with pytest.raises(AppError):
        run(make_gateway(tmp_path, main, spare), Deadline(10, 3))
    assert main.calls + spare.calls == 3


def test_worst_case_calls_within_limit(tmp_path):
    bad = '{"status": "ok"'
    main = Flaky("m", down(), bad, down(), bad)
    spare = Flaky("f")
    with pytest.raises(AppError) as error:
        run(make_gateway(tmp_path, main, spare), Deadline(10, 6))
    assert error.value.kind == "invalid_output"
    assert main.calls + spare.calls == 4


def test_backoff_grows_and_respects_retry_after():
    assert backoff(1, 1, 10) <= 1.5 and backoff(3, 1, 10) >= 2
    assert backoff(1, 1, 10, retry_after=7) == 7


def test_breaker_opens_on_availability_errors_only():
    breaker = Breaker("x", 3, 60, 0.05)
    for kind in ("auth", "bad_request", "invalid_output"):
        breaker.failure(kind)
    assert breaker.state == "closed"
    for _ in range(3):
        breaker.failure("unavailable")
    assert breaker.state == "open" and not breaker.allow()
    time.sleep(0.15)
    assert breaker.allow() and breaker.state == "half_open"
    assert not breaker.allow()
    breaker.success()
    assert breaker.state == "closed"


def test_open_breaker_skips_provider(tmp_path):
    main = Flaky("m")
    gw = make_gateway(tmp_path, main, attempts=1, threshold=2)
    for _ in range(2):
        with pytest.raises(AppError):
            run(gw)
    calls = main.calls
    with pytest.raises(AppError) as error:
        run(gw)
    assert main.calls == calls
    assert error.value.kind == "unavailable" and error.value.retry_after


def test_no_retry_after_breaker_opened(tmp_path):
    main = Flaky("m")
    gw = make_gateway(tmp_path, main, attempts=3, threshold=1)
    with pytest.raises(AppError):
        run(gw)
    assert main.calls == 1


def test_gemini_invalid_key_is_auth():
    import httpx
    import openai
    from app.providers.openai_compat import to_provider_error
    response = httpx.Response(400, request=httpx.Request("POST", "http://x"))
    error = openai.BadRequestError("Error code: 400 - Please pass a valid API key", response=response, body=None)
    assert to_provider_error(error).kind == "auth"
    other = openai.BadRequestError("Error code: 400 - context too long", response=response, body=None)
    assert to_provider_error(other).kind == "bad_request"


def test_semaphore_refuses_when_busy(tmp_path):
    gw = make_gateway(tmp_path, Flaky("m", answer(card())), concurrency=1, wait_s=0.05)
    gw.slots.acquire()
    with pytest.raises(AppError) as error:
        run(gw)
    assert error.value.kind == "busy"


def test_user_limiter_window():
    limiter = UserLimiter(2)
    limiter.check("a")
    limiter.check("a")
    limiter.check("b")
    with pytest.raises(AppError) as error:
        limiter.check("a")
    assert error.value.kind == "user_limit" and error.value.retry_after > 50


def test_attempt_timeout_cuts_slow_provider(make_client):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="timeout", LLM_TIMEOUT_S="0.2",
                         REQUEST_TIMEOUT_S="1.5")
    started = time.monotonic()
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    body = wait(client, r.json()["id"], timeout=5)
    assert body["status"] == "failed" and body["error"]["kind"] == "timeout"
    assert time.monotonic() - started < 2.5


def test_health_shows_open_breaker(make_client):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="unavailable", BREAKER_THRESHOLD="2")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    wait(client, r.json()["id"])
    health = client.get("/api/health").json()
    assert health["status"] == "degraded"
    assert health["extra"]["llm"]["routes"][0]["breaker"] == "open"


def test_health_survives_storage_failure(make_client):
    client = make_client()
    client.app.state.service.store.close()
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["storage"] == "error" and r.json()["status"] == "degraded"


def test_fallback_marked_in_result(make_client):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="unavailable", LLM_FALLBACK_MODELS="spare")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    body = wait(client, r.json()["id"])
    assert body["status"] == "done" and body["origin"] == "fallback"


def test_degraded_rules_after_failure(make_client):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="rate_limit_day", DEGRADED_RULES="1")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    body = wait(client, r.json()["id"])
    assert body["status"] == "done" and body["origin"] == "degraded"
    assert "правилами без моделі" in body["result"]["warnings"][0]


def test_ai_switch_off_uses_rules(make_client):
    client = make_client(AI_ENABLED="0", DEGRADED_RULES="1")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    assert wait(client, r.json()["id"])["origin"] == "degraded"
    assert client.get("/api/health").json()["extra"]["llm"]["enabled"] is False


def test_cache_hit_bypass_and_owner(make_client):
    client = make_client()
    other = {"Authorization": "Bearer other-token-456"}
    payload = {"subject": "db", "posted": today(), "text": TEXT}
    first = wait(client, client.post("/api/analyses", headers=AUTH, json=payload).json()["id"])
    second = wait(client, client.post("/api/analyses", headers=AUTH, json=payload).json()["id"])
    fresh = wait(client, client.post("/api/analyses", headers=AUTH, json={**payload, "fresh": True}).json()["id"])
    stranger = wait(client, client.post("/api/analyses", headers=other, json=payload).json()["id"], headers=other)
    assert [first["origin"], second["origin"], fresh["origin"], stranger["origin"]] == ["mock", "cache", "mock", "mock"]
    assert second["result"]["tasks"] == first["result"]["tasks"]


def test_cache_key_covers_model_version_and_owner():
    request = orchestration.build_request(TEXT, "ШІ", "v1", "r1")
    base = orchestration.cache_key(request, "m", "a")
    assert base != orchestration.cache_key(request, "m", "b")
    assert base != orchestration.cache_key(request, "m2", "a")
    changed = request.model_copy(update={"metadata": {**request.metadata, "prompt_version": "extract/v2"}})
    assert base != orchestration.cache_key(changed, "m", "a")


def test_failed_calls_are_not_cached(make_client):
    client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="invalid_json")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    assert wait(client, r.json()["id"])["status"] == "failed"
    assert client.get("/api/health").json()["extra"]["llm"]["cache_entries"] == 0


def test_embed_failure_degrades_similar_only(make_client):
    client = make_client(EMBED_FAIL="1")
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": TEXT})
    body = wait(client, r.json()["id"])
    assert body["status"] == "done"
    assert any("пошук за змістом" in w for w in body["result"]["warnings"])


def post(client, text=TEXT, headers=AUTH):
    return client.post("/api/analyses", headers=headers, json={"subject": "db", "posted": today(), "text": text})


HTTP_KINDS = {"validation", "bad_request", "unauthorized", "not_found", "conflict", "user_limit", "internal"}
JOB_ENV = {"rate_limit": dict(MOCK_FAILURE_KIND="rate_limit"),
           "budget": dict(LLM_PROVIDER="recorded", RECORD_MODE="replay", BUDGET_DAILY_USD="0.0000001"),
           "invalid_output": dict(MOCK_FAILURE_KIND="invalid_json"),
           "auth": dict(MOCK_FAILURE_KIND="auth"),
           "disabled": dict(AI_ENABLED="0"),
           "unavailable": dict(MOCK_FAILURE_KIND="unavailable"),
           "timeout": dict(MOCK_FAILURE_KIND="timeout", LLM_TIMEOUT_S="0.05", REQUEST_TIMEOUT_S="0.5"),
           "busy": dict(LLM_MAX_CONCURRENCY="1", CONCURRENCY_WAIT_S="0.05")}


def http_error(kind, make_client, monkeypatch):
    if kind == "validation":
        return post(make_client(), "x")
    if kind == "bad_request":
        return make_client().post("/api/tasks", headers=AUTH, json={"analysis_id": "an_x", "card": 0})
    if kind == "unauthorized":
        return make_client().get("/api/tasks")
    if kind == "not_found":
        return make_client().get("/api/analyses/an_missing", headers=AUTH)
    if kind == "conflict":
        client = make_client(MOCK_FAILURE_RATE="1", MOCK_FAILURE_KIND="auth")
        analysis = wait(client, post(client).json()["id"])
        return client.post("/api/tasks", headers={**AUTH, "Idempotency-Key": uuid.uuid4().hex},
                           json={"analysis_id": analysis["id"], "card": 0})
    if kind == "user_limit":
        client = make_client(USER_RATE_PER_MIN="1")
        post(client)
        return post(client, TEXT + " ще раз")
    client = TestClient(make_client().app, raise_server_exceptions=False)
    monkeypatch.setattr("app.service.Service.tasks", lambda *a: 1 / 0)
    return client.get("/api/tasks", headers=AUTH)


def job_error(kind, make_client):
    if kind == "interrupted":
        client = make_client()
        store = client.app.state.service.store
        row, _ = store.create_analysis("tester", "rid-int", "db", today(), TEXT, None)
        store.update_analysis(row["id"], status="running", stage="extract")
        client = make_client()
        return client.get(f"/api/analyses/{row['id']}", headers=AUTH).json()["error"]
    env = dict(JOB_ENV[kind])
    if "MOCK_FAILURE_KIND" in env:
        env["MOCK_FAILURE_RATE"] = "1"
    client = make_client(**env)
    if kind == "busy":
        client.app.state.service.gateway.slots.acquire()
    body = wait(client, post(client).json()["id"])
    assert body["status"] == "failed"
    return body["error"]


def test_catalog_is_fully_covered():
    assert HTTP_KINDS | set(JOB_ENV) | {"interrupted"} == set(CATALOG)


@pytest.mark.parametrize("kind", sorted(CATALOG))
def test_every_error_kind(kind, make_client, monkeypatch):
    if kind in HTTP_KINDS:
        response = http_error(kind, make_client, monkeypatch)
        assert response.status_code == CATALOG[kind].status
        assert response.headers.get("X-Request-ID")
        error = response.json()["error"]
        if kind == "user_limit":
            assert int(response.headers["Retry-After"]) > 0
    else:
        error = job_error(kind, make_client)
    assert error["kind"] == kind
    assert error["retryable"] == CATALOG[kind].retryable
    assert error["request_id"]
    assert error["message"]
    assert "ZeroDivision" not in json.dumps(error) and "Traceback" not in json.dumps(error)
