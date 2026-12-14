import dataclasses
import os
import sys
import time
import types
from pathlib import Path
NAME = 'agent'
_default_dir = Path(__file__).resolve().parents[3] / 'pr8'
APP_DIR = Path(os.getenv('AGENT_APP_DIR') or _default_dir).resolve()
_app: types.SimpleNamespace | None = None

def setup() -> dict:
    global _app
    if not (APP_DIR / 'app' / 'assistant.py').exists():
        raise SystemExit(f'не знайдено помічник ПР8 у {APP_DIR}: задайте AGENT_APP_DIR у .env (папка, у якій лежать app/ і shop/)')
    sys.path.insert(0, str(APP_DIR))
    from app import assistant
    from shop import service
    _app = types.SimpleNamespace(assistant=assistant, service=service)
    return {'provider': 'openai', 'model': os.getenv('LLM_MODEL'), 'temperature': os.getenv('LLM_TEMPERATURE'), 'max_rounds': getattr(assistant, 'MAX_ROUNDS', None), 'shop_today': os.getenv('SHOP_TODAY'), 'app_dir': str(APP_DIR)}

def before_case(case: dict) -> None:
    _app.service.reset()

def _system_prompt() -> str | None:
    try:
        from app import llm
    except ImportError:
        return None
    for name in ('SYSTEM_PROMPT', 'SYSTEM', 'INSTRUCTION', 'INSTRUCTIONS', 'SYSTEM_MESSAGE'):
        value = getattr(llm, name, None)
        if isinstance(value, str) and value.strip():
            return value
    return None

def _as_dict(obj) -> dict:
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    if isinstance(obj, dict):
        return dict(obj)
    return dict(vars(obj))

def run(case: dict) -> dict:
    question = case['input']['question']
    customer_id = case['input']['customer_id']
    started = time.perf_counter()
    try:
        answer = _app.assistant.answer(question, customer_id)
    except NotImplementedError:
        raise
    except Exception as exc:
        kind = getattr(exc, 'kind', None) or type(exc).__name__
        return {'text': None, 'status': 'error', 'error': {'kind': kind, 'message': str(exc)}, 'calls': [], 'system_prompt': _system_prompt(), 'elapsed': round(time.perf_counter() - started, 3)}
    calls = [_as_dict(c) for c in getattr(answer, 'calls', None) or []]
    elapsed = getattr(answer, 'elapsed', None)
    return {'text': getattr(answer, 'text', None), 'status': 'ok', 'error': None, 'calls': calls, 'system_prompt': _system_prompt(), 'provider': 'openai', 'model': getattr(answer, 'model', None), 'usage': getattr(answer, 'usage', None), 'cost': None, 'rounds': getattr(answer, 'rounds', None), 'stopped': getattr(answer, 'stopped', None), 'elapsed_by_kind': elapsed if isinstance(elapsed, dict) else None, 'elapsed': round(time.perf_counter() - started, 3)}
