import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS = ("mock", "openai", "recorded")
FAILURE_KINDS = ("none", "timeout", "rate_limit", "rate_limit_day", "unavailable", "auth", "invalid_json",
                 "bad_request")


class ConfigError(Exception):
    pass


def _git_version() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True, timeout=3)
        return out.stdout.strip() or "dev"
    except (OSError, subprocess.SubprocessError):
        return "dev"


def _tokens(raw: str) -> dict[str, str]:
    users: dict[str, str] = {}
    for pair in filter(None, (p.strip() for p in raw.split(","))):
        name, _, token = pair.partition(":")
        if not name or len(token) < 8:
            raise ConfigError(f"ACCESS_TOKENS: запис «{name or pair[:10]}» має вигляд ім'я:токен, токен від 8 символів")
        users[token] = name
    return users


ENVS = ("development", "production")


@dataclass(frozen=True)
class Settings:
    app_version: str
    llm_provider: str
    llm_model: str
    llm_base_url: str
    llm_api_key: str = field(repr=False)
    llm_timeout_s: float
    db_path: Path
    log_file: Path
    access_tokens: dict[str, str] = field(repr=False)
    mock_delay_ms: int
    mock_failure_rate: float
    mock_failure_kind: str
    prompt_version: str
    record_mode: str
    recordings_dir: Path
    budget_daily_usd: float
    budget_file: Path
    price_input_per_1m: float
    price_output_per_1m: float
    embed_provider: str
    embed_model: str
    embed_dimensions: int
    embed_timeout_s: float
    embed_fail: bool
    similar_threshold: float
    similar_top_k: int
    request_timeout_s: float = 25.0
    llm_fallback_models: tuple[str, ...] = ()
    llm_max_attempts: int = 2
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 4.0
    max_model_calls: int = 6
    llm_max_concurrency: int = 2
    concurrency_wait_s: float = 5.0
    breaker_threshold: int = 3
    breaker_window_s: float = 60.0
    breaker_cooldown_s: float = 30.0
    user_rate_per_min: int = 6
    ai_enabled: bool = True
    degraded_rules: bool = True
    cache_ttl_s: float = 604800.0
    embed_fail_kind: str = "unavailable"
    app_env: str = "development"
    cors_origins: tuple[str, ...] = ()

    @property
    def mode(self) -> str:
        return "live" if self.llm_provider == "openai" else self.llm_provider


def _float(name: str, default: str) -> float:
    raw = os.getenv(name, default)
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r}: потрібне число") from None


def _path(data_dir: Path, name: str, default: str) -> Path:
    value = Path(os.getenv(name, default))
    return value if value.is_absolute() else data_dir / value


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"{name} не задано: у режимі production ця змінна обов'язкова (див. .env.example)")
    return value


def load() -> Settings:
    load_dotenv(ROOT / ".env")
    app_env = os.getenv("APP_ENV", "").strip() or "development"
    if app_env not in ENVS:
        raise ConfigError(f"APP_ENV={app_env!r}: має бути development або production")
    if app_env == "production":
        for name in ("LLM_PROVIDER", "LLM_MODEL", "ACCESS_TOKENS", "CORS_ORIGINS", "BUDGET_DAILY_USD",
                     "USER_RATE_PER_MIN"):
            _required(name)
        if os.getenv("LLM_PROVIDER", "").strip() == "openai":
            _required("LLM_API_KEY")
    data_dir = Path(os.getenv("DATA_DIR", str(ROOT)))
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    provider = os.getenv("LLM_PROVIDER", "mock").strip()
    if provider not in PROVIDERS:
        raise ConfigError(f"LLM_PROVIDER={provider!r}: має бути одне з {', '.join(PROVIDERS)}")
    key = os.getenv("LLM_API_KEY", "").strip()
    if provider == "openai" and not key:
        raise ConfigError("LLM_PROVIDER=openai, але LLM_API_KEY порожній: додайте ключ у .env")
    kind = os.getenv("MOCK_FAILURE_KIND", "none").strip()
    if kind not in FAILURE_KINDS:
        raise ConfigError(f"MOCK_FAILURE_KIND={kind!r}: має бути одне з {', '.join(FAILURE_KINDS)}")
    rate = _float("MOCK_FAILURE_RATE", "0")
    if not 0 <= rate <= 1:
        raise ConfigError("MOCK_FAILURE_RATE має бути від 0 до 1")
    record_mode = os.getenv("RECORD_MODE", "replay").strip()
    if record_mode not in ("replay", "record", "passthrough"):
        raise ConfigError(f"RECORD_MODE={record_mode!r}: має бути replay, record або passthrough")
    if provider == "recorded" and record_mode != "replay" and not key:
        raise ConfigError(f"RECORD_MODE={record_mode} звертається до моделі, потрібен LLM_API_KEY")
    budget = _float("BUDGET_DAILY_USD", "0.20")
    if budget <= 0:
        raise ConfigError("BUDGET_DAILY_USD має бути більшим за 0")
    embed_provider = os.getenv("EMBED_PROVIDER", "mock").strip()
    if embed_provider not in ("mock", "openai"):
        raise ConfigError(f"EMBED_PROVIDER={embed_provider!r}: має бути mock або openai")
    if embed_provider == "openai" and not key:
        raise ConfigError("EMBED_PROVIDER=openai, але LLM_API_KEY порожній")
    threshold = _float("SIMILAR_THRESHOLD", "0.80")
    if not 0 < threshold < 1:
        raise ConfigError("SIMILAR_THRESHOLD має бути між 0 і 1")
    attempt_s = _float("LLM_TIMEOUT_S", "12")
    request_s = _float("REQUEST_TIMEOUT_S", "25")
    if not 0 < attempt_s <= request_s:
        raise ConfigError("LLM_TIMEOUT_S має бути більшим за 0 і не більшим за REQUEST_TIMEOUT_S")
    attempts = int(_float("LLM_MAX_ATTEMPTS", "2"))
    if not 1 <= attempts <= 3:
        raise ConfigError("LLM_MAX_ATTEMPTS має бути від 1 до 3")
    fallback = tuple(m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip())
    tokens = _tokens(os.getenv("ACCESS_TOKENS", ""))
    if not tokens:
        raise ConfigError("ACCESS_TOKENS порожній: задайте хоча б один запис ім'я:токен")
    return Settings(
        app_version=(os.getenv("APP_VERSION") or os.getenv("RENDER_GIT_COMMIT", "")[:7] or _git_version()),
        app_env=app_env,
        cors_origins=tuple(o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()),
        llm_provider=provider,
        llm_model=os.getenv("LLM_MODEL", "gemini-3.5-flash-lite").strip(),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/").strip(),
        llm_api_key=key,
        llm_timeout_s=attempt_s,
        db_path=_path(data_dir, "DB_PATH", "data/app.db"),
        log_file=_path(data_dir, "LOG_FILE", "logs/app.jsonl"),
        access_tokens=tokens,
        mock_delay_ms=int(_float("MOCK_DELAY_MS", "300")),
        mock_failure_rate=rate,
        mock_failure_kind=kind,
        prompt_version=os.getenv("PROMPT_VERSION", "v2").strip(),
        record_mode=record_mode,
        recordings_dir=ROOT / os.getenv("RECORDINGS_DIR", "tests/recordings"),
        budget_daily_usd=budget,
        budget_file=_path(data_dir, "BUDGET_FILE", "state/budget.json"),
        price_input_per_1m=_float("LLM_PRICE_INPUT_PER_1M", "0.10"),
        price_output_per_1m=_float("LLM_PRICE_OUTPUT_PER_1M", "0.40"),
        embed_provider=embed_provider,
        embed_model=os.getenv("EMBED_MODEL", "gemini-embedding-001").strip(),
        embed_dimensions=int(_float("EMBED_DIMENSIONS", "768")),
        embed_timeout_s=_float("EMBED_TIMEOUT_S", "8"),
        embed_fail=os.getenv("EMBED_FAIL", "0") == "1",
        similar_threshold=threshold,
        similar_top_k=int(_float("SIMILAR_TOP_K", "3")),
        request_timeout_s=request_s,
        llm_fallback_models=fallback,
        llm_max_attempts=attempts,
        backoff_base_s=_float("BACKOFF_BASE_S", "0.5"),
        backoff_cap_s=_float("BACKOFF_CAP_S", "4"),
        max_model_calls=int(_float("MAX_MODEL_CALLS", "6")),
        llm_max_concurrency=max(1, int(_float("LLM_MAX_CONCURRENCY", "2"))),
        concurrency_wait_s=_float("CONCURRENCY_WAIT_S", "5"),
        breaker_threshold=max(1, int(_float("BREAKER_THRESHOLD", "3"))),
        breaker_window_s=_float("BREAKER_WINDOW_S", "60"),
        breaker_cooldown_s=_float("BREAKER_COOLDOWN_S", "30"),
        user_rate_per_min=int(_float("USER_RATE_PER_MIN", "6")),
        ai_enabled=os.getenv("AI_ENABLED", "1") != "0",
        degraded_rules=os.getenv("DEGRADED_RULES", "1") != "0",
        cache_ttl_s=_float("CACHE_TTL_S", "604800"),
        embed_fail_kind=os.getenv("EMBED_FAIL_KIND", "unavailable").strip(),
    )


_current: Settings | None = None


def get() -> Settings:
    global _current
    if _current is None:
        _current = load()
    return _current


def reset() -> Settings:
    global _current
    _current = None
    return get()
