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
    text_min: int = 20
    text_max: int = 4000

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
    tokens = _tokens(os.getenv("ACCESS_TOKENS", ""))
    if not tokens:
        raise ConfigError("ACCESS_TOKENS порожній: задайте хоча б один запис ім'я:токен")
    return Settings(
        app_version=os.getenv("APP_VERSION") or _git_version(),
        llm_provider=provider,
        llm_model=os.getenv("LLM_MODEL", "gemini-3.1-flash-lite").strip(),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/").strip(),
        llm_api_key=key,
        llm_timeout_s=_float("LLM_TIMEOUT_S", "15"),
        db_path=ROOT / os.getenv("DB_PATH", "data/app.db"),
        log_file=ROOT / os.getenv("LOG_FILE", "logs/app.jsonl"),
        access_tokens=tokens,
        mock_delay_ms=int(_float("MOCK_DELAY_MS", "300")),
        mock_failure_rate=rate,
        mock_failure_kind=kind,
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
