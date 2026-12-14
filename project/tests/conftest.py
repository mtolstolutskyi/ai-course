import datetime
import socket
import time

import pytest
from fastapi.testclient import TestClient

from app import settings as config
from app import telemetry
from app.main import create_app
from app.service import Service

LOCAL = ("127.0.0.1", "::1", "localhost", "testserver")
REAL_GETADDRINFO = socket.getaddrinfo
REAL_CONNECT = socket.socket.connect


def offline_only(host):
    if host not in LOCAL:
        raise RuntimeError(f"тест звернувся в мережу: {host}")


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        return

    def connect(sock, address):
        offline_only(address[0] if isinstance(address, tuple) else address)
        return REAL_CONNECT(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        offline_only(host)
        return REAL_GETADDRINFO(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


TOKEN = "test-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("ACCESS_TOKENS", f"tester:{TOKEN},other:other-token-456")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "logs" / "app.jsonl"))
    monkeypatch.setenv("MOCK_DELAY_MS", "0")
    monkeypatch.setenv("MOCK_FAILURE_RATE", "0")
    monkeypatch.setenv("MOCK_FAILURE_KIND", "none")
    monkeypatch.setenv("APP_VERSION", "test")
    monkeypatch.setenv("BUDGET_FILE", str(tmp_path / "state" / "budget.json"))
    monkeypatch.setenv("RECORD_MODE", "replay")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("PROMPT_VERSION", "v1")
    monkeypatch.setenv("EMBED_PROVIDER", "mock")
    monkeypatch.setenv("EMBED_FAIL", "0")
    monkeypatch.setenv("EMBED_FAIL_KIND", "unavailable")
    monkeypatch.setenv("LLM_TIMEOUT_S", "12")
    monkeypatch.setenv("REQUEST_TIMEOUT_S", "25")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "")
    monkeypatch.setenv("LLM_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("BACKOFF_BASE_S", "0.01")
    monkeypatch.setenv("BACKOFF_CAP_S", "0.05")
    monkeypatch.setenv("MAX_MODEL_CALLS", "6")
    monkeypatch.setenv("BREAKER_THRESHOLD", "3")
    monkeypatch.setenv("BREAKER_COOLDOWN_S", "30")
    monkeypatch.setenv("USER_RATE_PER_MIN", "100")
    monkeypatch.setenv("AI_ENABLED", "1")
    monkeypatch.setenv("DEGRADED_RULES", "0")
    monkeypatch.setenv("CACHE_TTL_S", "604800")
    return tmp_path


@pytest.fixture
def make_client(env, monkeypatch):
    created = []

    def make(**overrides):
        for key, value in overrides.items():
            monkeypatch.setenv(key, str(value))
        settings = config.reset()
        telemetry.setup(settings.log_file, console=False)
        service = Service(settings)
        client = TestClient(create_app(service))
        created.append(service)
        return client

    yield make
    for service in created:
        service.hub.shutdown()
        service.store.close()


@pytest.fixture
def client(make_client):
    return make_client()


def today() -> str:
    return datetime.date.today().isoformat()


def wait(client, analysis_id: str, headers=AUTH, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/analyses/{analysis_id}", headers=headers).json()
        if body["status"] in ("done", "failed", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError("розбір не завершився вчасно")
