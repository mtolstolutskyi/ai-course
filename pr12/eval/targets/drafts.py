import logging
import os
import sys
import time
import types
from pathlib import Path
NAME = 'drafts'
_default_dir = Path(__file__).resolve().parents[3] / 'pr11'
APP_DIR = Path(os.getenv('DRAFTS_APP_DIR') or _default_dir).resolve()
USE_CACHE = os.getenv('EVAL_USE_CACHE', '0') == '1'
_app: types.SimpleNamespace | None = None

def setup() -> dict:
    global _app
    if not (APP_DIR / 'app' / 'drafting.py').exists():
        raise SystemExit(f'не знайдено застосунок ПР11 у {APP_DIR}: задайте DRAFTS_APP_DIR у .env (папка, у якій лежить app/)')
    sys.path.insert(0, str(APP_DIR))
    from app import drafting, gateway, samples
    from app.providers.base import ProviderError
    try:
        from app import telemetry
        telemetry.setup()
        root = logging.getLogger()
        for handler in list(root.handlers):
            if isinstance(handler, logging.StreamHandler) and (not isinstance(handler, logging.FileHandler)):
                root.removeHandler(handler)
    except Exception:
        pass
    _app = types.SimpleNamespace(drafting=drafting, gateway=gateway, samples=samples, ProviderError=ProviderError)
    config: dict = {}
    try:
        config.update(gateway.settings())
    except Exception:
        pass
    config['prompt_version'] = getattr(drafting, 'PROMPT_VERSION', None)
    config['temperature'] = getattr(gateway, 'TEMPERATURE', None)
    config['max_tokens'] = getattr(gateway, 'MAX_TOKENS', None)
    config['app_dir'] = str(APP_DIR)
    config['use_cache'] = USE_CACHE
    return config

def before_case(case: dict) -> None:
    sample = case['input']
    registry = getattr(_app.samples, '_by_id', None)
    if isinstance(registry, dict) and sample.get('id'):
        registry[sample['id']] = sample

def _error(kind: str, message: str, started: float, **extra) -> dict:
    return {'text': None, 'status': 'error', 'error': {'kind': kind, 'message': message}, 'calls': [], 'elapsed': round(time.perf_counter() - started, 3), **extra}

def run(case: dict) -> dict:
    sample = dict(case['input'])
    started = time.perf_counter()
    try:
        request = _app.drafting.build_request(sample)
    except NotImplementedError:
        raise
    except Exception as exc:
        return _error(type(exc).__name__, str(exc), started)
    metadata = dict(getattr(request, 'metadata', {}) or {})
    metadata.setdefault('request_id', sample.get('id'))
    metadata['fresh'] = not USE_CACHE
    metadata['eval'] = True
    request.metadata = metadata
    system_prompt = next((m.get('content') for m in request.messages if isinstance(m, dict) and m.get('role') == 'system'), None)
    pieces: list[str] = []
    statuses: list[dict] = []
    try:
        result = _app.gateway.generate(request, pieces.append, statuses.append, lambda: False)
        if isinstance(result, dict):
            result = result['result']
    except _app.ProviderError as exc:
        return _error(exc.kind, exc.message, started, system_prompt=system_prompt, statuses=statuses)
    except TypeError as exc:
        raise SystemExit(f'gateway.generate викликано не так, як очікує ваш шлюз ({exc}); підлаштуйте run() в eval/targets/drafts.py') from exc
    text = getattr(result, 'text', None) or ''.join(pieces)
    try:
        warnings = list(_app.drafting.check(text, sample) or [])
    except NotImplementedError:
        warnings = []
    return {'text': text, 'status': 'ok', 'error': None, 'calls': [], 'system_prompt': system_prompt, 'provider': getattr(result, 'provider', None), 'model': getattr(result, 'model', None), 'usage': getattr(result, 'usage', None), 'cost': getattr(result, 'cost', None), 'cost_estimated': getattr(result, 'cost_estimated', False), 'cached': getattr(result, 'cached', False), 'fallback': any((s.get('fallback') for s in statuses if isinstance(s, dict))), 'attempts': max((s.get('attempt', 0) for s in statuses if isinstance(s, dict)), default=None), 'warnings': warnings, 'elapsed': round(time.perf_counter() - started, 3)}
