import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS = ("mock", "openai", "recorded")
FAILURE_KINDS = ("none", "timeout", "rate_limit", "unavailable", "auth", "invalid_json", "bad_request")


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

    @property
    def mode(self) -> str:
        return "live" if self.llm_provider == "openai" else self.llm_provider


def _float(name: str, default: str) -> float:
    raw = os.getenv(name, default)
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r}: потрібне число") from None


def load() -> Settings:
    load_dotenv(ROOT / ".env")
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
    tokens = _tokens(os.getenv("ACCESS_TOKENS", ""))
    if not tokens:
        raise ConfigError("ACCESS_TOKENS порожній: задайте хоча б один запис ім'я:токен")
    return Settings(
        app_version=os.getenv("APP_VERSION") or _git_version(),
        llm_provider=provider,
        llm_model=os.getenv("LLM_MODEL", "gemini-3.5-flash-lite").strip(),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/").strip(),
        llm_api_key=key,
        llm_timeout_s=_float("LLM_TIMEOUT_S", "15"),
        db_path=ROOT / os.getenv("DB_PATH", "data/app.db"),
        log_file=ROOT / os.getenv("LOG_FILE", "logs/app.jsonl"),
        access_tokens=tokens,
        mock_delay_ms=int(_float("MOCK_DELAY_MS", "300")),
        mock_failure_rate=rate,
        mock_failure_kind=kind,
        prompt_version=os.getenv("PROMPT_VERSION", "v1").strip(),
        record_mode=record_mode,
        recordings_dir=ROOT / os.getenv("RECORDINGS_DIR", "tests/recordings"),
        budget_daily_usd=budget,
        budget_file=ROOT / os.getenv("BUDGET_FILE", "state/budget.json"),
        price_input_per_1m=_float("LLM_PRICE_INPUT_PER_1M", "0.10"),
        price_output_per_1m=_float("LLM_PRICE_OUTPUT_PER_1M", "0.40"),
        embed_provider=embed_provider,
        embed_model=os.getenv("EMBED_MODEL", "gemini-embedding-001").strip(),
        embed_dimensions=int(_float("EMBED_DIMENSIONS", "768")),
        embed_timeout_s=_float("EMBED_TIMEOUT_S", "8"),
        embed_fail=os.getenv("EMBED_FAIL", "0") == "1",
        similar_threshold=threshold,
        similar_top_k=int(_float("SIMILAR_TOP_K", "3")),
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
