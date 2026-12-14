import pytest

from app import settings as config

PROD = {"APP_ENV": "production", "LLM_PROVIDER": "mock", "LLM_MODEL": "gemini-3.5-flash-lite",
        "ACCESS_TOKENS": "demo:demo-token-123", "CORS_ORIGINS": "https://example.onrender.com",
        "BUDGET_DAILY_USD": "0.05", "USER_RATE_PER_MIN": "4"}


@pytest.mark.parametrize("missing", sorted(PROD))
def test_production_requires_variable(env, monkeypatch, missing):
    for name, value in PROD.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(missing, "")
    if missing == "APP_ENV":
        config.reset()
        return
    with pytest.raises(config.ConfigError, match=missing):
        config.reset()


def test_production_with_openai_requires_key(env, monkeypatch):
    for name, value in PROD.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "")
    with pytest.raises(config.ConfigError, match="LLM_API_KEY"):
        config.reset()


def test_data_dir_moves_state(env, monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "persist"))
    monkeypatch.setenv("DB_PATH", "data/app.db")
    monkeypatch.setenv("BUDGET_FILE", "state/budget.json")
    s = config.reset()
    assert s.db_path == tmp_path / "persist" / "data" / "app.db"
    assert s.budget_file == tmp_path / "persist" / "state" / "budget.json"


def test_version_from_platform_commit(env, monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "0123456789abcdef")
    assert config.reset().app_version == "0123456"


def test_ready_and_cors(make_client):
    client = make_client(CORS_ORIGINS="https://allowed.example")
    r = client.get("/api/ready")
    assert r.status_code == 200 and r.json()["ready"] is True
    ok = client.options("/api/tasks", headers={"Origin": "https://allowed.example",
                                               "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "https://allowed.example"
    bad = client.options("/api/tasks", headers={"Origin": "https://evil.example",
                                                "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in bad.headers


def test_wrong_token_of_same_length_rejected(client):
    r = client.get("/api/tasks", headers={"Authorization": "Bearer test-token-124"})
    assert r.status_code == 401
