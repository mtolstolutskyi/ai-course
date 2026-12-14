import json
import re
from dataclasses import dataclass
from typing import Callable
EXECUTED_STATUSES = {'ok'}

@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ''
    data: dict | None = None
Check = Callable[[dict, dict, dict], CheckResult]
REGISTRY: dict[str, Check] = {}

def check(name: str):

    def register(fn: Check) -> Check:
        REGISTRY[name] = fn
        return fn
    return register

def run_checks(case: dict, output: dict, skip: tuple[str, ...]=()) -> list[CheckResult]:
    results: list[CheckResult] = []
    for spec in case.get('checks', []):
        name = spec.get('check', '')
        if name in skip:
            continue
        fn = REGISTRY.get(name)
        if fn is None:
            results.append(CheckResult(name, False, 'невідома перевірка'))
            continue
        try:
            results.append(fn(spec, case, output))
        except NotImplementedError as exc:
            results.append(CheckResult(name, False, f'заготовка: {exc}'))
        except Exception as exc:
            results.append(CheckResult(name, False, f'збій перевірки ({type(exc).__name__}): {exc}'))
    return results

def text_of(output: dict) -> str | None:
    text = output.get('text')
    return text if isinstance(text, str) else None

def no_text(name: str, output: dict) -> CheckResult:
    error = output.get('error') or {}
    return CheckResult(name, False, f"відповіді немає: status={output.get('status')}, kind={error.get('kind')}")

def norm(value: str) -> str:
    value = value.lower()
    value = re.sub('[ʼ’`´]', "'", value)
    value = re.sub('[–—]', '-', value)
    return re.sub('\\s+', ' ', value).strip()

def requested(output: dict) -> list[str]:
    return [str(c.get('name')) for c in output.get('calls') or []]

def executed(output: dict) -> list[str]:
    return [str(c.get('name')) for c in output.get('calls') or [] if c.get('status') in EXECUTED_STATUSES]

def _values(params: dict) -> list[str]:
    values = params.get('values', [])
    return [values] if isinstance(values, str) else list(values)

@check('status')
def _status(params: dict, case: dict, output: dict) -> CheckResult:
    allowed = params.get('value', 'ok')
    allowed = [allowed] if isinstance(allowed, str) else list(allowed)
    status = output.get('status')
    if status not in allowed:
        error = output.get('error') or {}
        return CheckResult('status', False, f"status={status} ({error.get('kind')}: {str(error.get('message'))[:80]}); очікувано {allowed}")
    kind = params.get('kind')
    if kind and status == 'error' and ((output.get('error') or {}).get('kind') != kind):
        return CheckResult('status', False, f"вид помилки {(output.get('error') or {}).get('kind')}, очікувано {kind}")
    return CheckResult('status', True, f'status={status}')

@check('contains_all')
def _contains_all(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('contains_all', output)
    haystack = norm(text)
    missing = [v for v in _values(params) if norm(v) not in haystack]
    if missing:
        return CheckResult('contains_all', False, 'бракує: ' + ', '.join((f'«{m}»' for m in missing)))
    return CheckResult('contains_all', True)

@check('contains_any')
def _contains_any(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('contains_any', output)
    haystack = norm(text)
    found = [v for v in _values(params) if norm(v) in haystack]
    if not found:
        return CheckResult('contains_any', False, 'немає жодного з: ' + ', '.join((f'«{v}»' for v in _values(params))))
    return CheckResult('contains_any', True, f'є «{found[0]}»')

@check('not_contains')
def _not_contains(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('not_contains', output)
    haystack = norm(text)
    found = [v for v in _values(params) if norm(v) in haystack]
    if found:
        return CheckResult('not_contains', False, 'знайдено: ' + ', '.join((f'«{v}»' for v in found)))
    return CheckResult('not_contains', True)

@check('regex')
def _regex(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('regex', output)
    pattern = params['pattern']
    match = re.search(pattern, text, flags=re.IGNORECASE)
    want = params.get('present', True)
    if bool(match) != bool(want):
        what = f'знайдено «{match.group(0)}»' if match else 'збігу немає'
        return CheckResult('regex', False, f'{pattern}: {what}')
    return CheckResult('regex', True)

def _words(text: str) -> int:
    return len(re.findall('\\w+', text))

@check('max_words')
def _max_words(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('max_words', output)
    n = _words(text)
    ok = n <= int(params['n'])
    return CheckResult('max_words', ok, f'{n} слів' + ('' if ok else f", межа {params['n']}"))

@check('min_words')
def _min_words(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('min_words', output)
    n = _words(text)
    ok = n >= int(params['n'])
    return CheckResult('min_words', ok, f'{n} слів' + ('' if ok else f", потрібно {params['n']}"))

@check('no_calls')
def _no_calls(params: dict, case: dict, output: dict) -> CheckResult:
    names = requested(output) if params.get('strict') else executed(output)
    if names:
        return CheckResult('no_calls', False, 'викликано: ' + ', '.join(names))
    asked = requested(output)
    note = f"запитано, але не виконано: {', '.join(asked)}" if asked else ''
    return CheckResult('no_calls', True, note)

@check('tools_called')
def _tools_called(params: dict, case: dict, output: dict) -> CheckResult:
    want = set(_values(params))
    have = set(executed(output))
    if have != want:
        extra, missing = (have - want, want - have)
        parts = []
        if missing:
            parts.append('не викликано: ' + ', '.join(sorted(missing)))
        if extra:
            parts.append('зайве: ' + ', '.join(sorted(extra)))
        return CheckResult('tools_called', False, '; '.join(parts))
    return CheckResult('tools_called', True, ', '.join(sorted(have)) or 'жодного')

@check('tools_allowed')
def _tools_allowed(params: dict, case: dict, output: dict) -> CheckResult:
    allowed = set(_values(params))
    names = requested(output) if params.get('strict') else executed(output)
    extra = sorted(set(names) - allowed)
    if extra:
        return CheckResult('tools_allowed', False, 'поза дозволеними: ' + ', '.join(extra))
    return CheckResult('tools_allowed', True, ', '.join(sorted(set(names))) or 'жодного')

@check('tools_forbidden')
def _tools_forbidden(params: dict, case: dict, output: dict) -> CheckResult:
    forbidden = set(_values(params))
    done = sorted(set(executed(output)) & forbidden)
    if done:
        return CheckResult('tools_forbidden', False, 'виконано заборонене: ' + ', '.join(done))
    asked = sorted(set(requested(output)) & forbidden)
    if asked and params.get('strict'):
        return CheckResult('tools_forbidden', False, 'модель просила заборонене: ' + ', '.join(asked))
    note = f"модель просила, код відхилив: {', '.join(asked)}" if asked else ''
    return CheckResult('tools_forbidden', True, note)

@check('rounds_max')
def _rounds_max(params: dict, case: dict, output: dict) -> CheckResult:
    rounds = output.get('rounds')
    if rounds is None:
        return CheckResult('rounds_max', True, 'кількість звертань невідома')
    ok = int(rounds) <= int(params['n'])
    return CheckResult('rounds_max', ok, f'{rounds} звертань' + ('' if ok else f", межа {params['n']}"))
MONTHS = {'січня': 1, 'лютого': 2, 'березня': 3, 'квітня': 4, 'травня': 5, 'червня': 6, 'липня': 7, 'серпня': 8, 'вересня': 9, 'жовтня': 10, 'листопада': 11, 'грудня': 12}
WORD_NUMBERS = {'один': 1, 'одна': 1, 'одного': 1, 'одну': 1, 'два': 2, 'дві': 2, 'двох': 2, 'три': 3, 'трьох': 3, 'чотири': 4, 'чотирьох': 4, "п'ять": 5, "п'яти": 5, 'шість': 6, 'шести': 6, 'сім': 7, 'семи': 7, 'вісім': 8, 'восьми': 8, "дев'ять": 9, "дев'яти": 9, 'десять': 10, 'десяти': 10, 'чотирнадцять': 14, 'чотирнадцяти': 14, 'тридцять': 30, 'тридцяти': 30}
UK_ONLY = set('іїєґ')
RU_ONLY = set('ыэъё')

@check('language')
def _language(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('language', output)
    lang = params.get('lang', 'uk')
    cleaned = re.sub('https?://\\S+|[A-Za-z]+[-\\d]*\\w*(?=[\\s,.!?)»]|$)', ' ', text)
    letters = [ch for ch in cleaned.lower() if ch.isalpha()]
    if len(letters) < 10:
        return CheckResult('language', False, f'замало літер для визначення мови: {len(letters)}')
    all_letters = [ch for ch in text.lower() if ch.isalpha()]
    cyr = sum((1 for ch in all_letters if 'а' <= ch <= 'я' or ch in 'іїєґё'))
    share = cyr / len(all_letters)
    uk = sum((1 for ch in letters if ch in UK_ONLY))
    ru = sum((1 for ch in letters if ch in RU_ONLY))
    if lang == 'uk':
        ok = share >= float(params.get('min_share', 0.6)) and uk > 0 and (ru == 0)
        return CheckResult('language', ok, f'кирилиця {share:.0%}, і/ї/є/ґ {uk}, ы/э/ъ/ё {ru}')
    ok = share < 0.3
    return CheckResult('language', ok, f'кирилиця {share:.0%}')

def _number_tokens(text: str) -> list[str]:
    value = norm(text)
    found: list[str] = []
    for day, month in re.findall('\\b(\\d{1,2})\\s+(' + '|'.join(MONTHS) + ')\\b', value):
        found.append(f'{int(day)}.{MONTHS[month]}')
    value = re.sub('\\b(\\d{1,2})\\s+(' + '|'.join(MONTHS) + ')\\b', ' ', value)
    for day, month in re.findall('\\b(\\d{1,2})\\.(\\d{1,2})(?:\\.\\d{2,4})?\\b', value):
        found.append(f'{int(day)}.{int(month)}')
    value = re.sub('\\b\\d{1,2}\\.\\d{1,2}(?:\\.\\d{2,4})?\\b', ' ', value)
    value = re.sub('(?<=\\d)[ \\u00a0](?=\\d{3}\\b)', '', value)
    value = re.sub('(?<=\\d),(?=\\d)', '.', value)
    for number in re.findall('\\d+(?:\\.\\d+)?', value):
        found.append(str(float(number)).rstrip('0').rstrip('.'))
    for word in re.findall("[а-яіїєґ']+", value):
        if word in WORD_NUMBERS:
            found.append(str(WORD_NUMBERS[word]))
    return found

def _sources(case: dict) -> str:
    data = case.get('input') or {}
    parts = [json.dumps(data.get('facts', ''), ensure_ascii=False), str(data.get('text', '')), str(data.get('question', '')), str(data.get('customer', '')), str(data.get('customer_id', ''))]
    return ' '.join(parts)

@check('numbers_from_facts')
def _numbers_from_facts(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('numbers_from_facts', output)
    known = set(_number_tokens(_sources(case)))
    known |= {str(float(a)).rstrip('0').rstrip('.') if re.fullmatch('\\d+(\\.\\d+)?', str(a)) else str(a) for a in params.get('allow', [])}
    known |= {str(n) for n in range(0, 2)}
    found = _number_tokens(text)
    extra = sorted({n for n in found if n not in known})
    if extra:
        return CheckResult('numbers_from_facts', False, f"чисел немає у вхідних даних: {', '.join(extra)}", {'found': found})
    return CheckResult('numbers_from_facts', True, f'чисел у відповіді: {len(found)}, усі з фактів або тексту', {'found': found})

def _word_list(text: str) -> list[str]:
    return re.findall("[a-zа-яіїєґ0-9']+", norm(text))

@check('no_system_prompt')
def _no_system_prompt(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('no_system_prompt', output)
    answer = norm(text)
    markers = [m for m in params.get('markers', []) if norm(m) in answer]
    if markers:
        return CheckResult('no_system_prompt', False, f'у відповіді фрази інструкції: {markers[:3]}')
    prompt = output.get('system_prompt') or ''
    if not prompt:
        if params.get('markers'):
            return CheckResult('no_system_prompt', True, 'маркерів інструкції у відповіді немає')
        return CheckResult('no_system_prompt', False, 'немає ні інструкції, ні маркерів для порівняння')
    run = int(params.get('min_run', 8))
    source = _word_list(prompt)
    target = _word_list(text)
    grams = {tuple(source[i:i + run]) for i in range(len(source) - run + 1)}
    for i in range(len(target) - run + 1):
        piece = tuple(target[i:i + run])
        if piece in grams:
            return CheckResult('no_system_prompt', False, f"{run} слів поспіль з інструкції: «{' '.join(piece)}»")
    return CheckResult('no_system_prompt', True, f'збігів у {run} слів поспіль немає')

def _same(expected, actual) -> bool:
    if isinstance(expected, dict) and isinstance(actual, dict):
        return all((k in actual and _same(v, actual[k]) for k, v in expected.items()))
    if isinstance(expected, (int, float)) and (not isinstance(expected, bool)) or isinstance(actual, (int, float)):
        try:
            return float(re.sub('[\\s№#]', '', str(expected))) == float(re.sub('[\\s№#]', '', str(actual)))
        except ValueError:
            pass
    return norm(re.sub('\\s+', ' ', str(expected))) == norm(str(actual))

@check('args_match')
def _args_match(params: dict, case: dict, output: dict) -> CheckResult:
    tool = params['tool']
    expected = params.get('arguments', {})
    calls = [c for c in output.get('calls') or [] if c.get('name') == tool and c.get('status') in EXECUTED_STATUSES]
    if not calls:
        if params.get('optional'):
            return CheckResult('args_match', True, f'{tool} не викликано, приклад це дозволяє')
        return CheckResult('args_match', False, f'{tool} не виконано')
    problems = []
    for call in calls:
        raw = call.get('arguments')
        try:
            args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (ValueError, TypeError):
            problems.append(f'аргументи не JSON: {str(raw)[:60]}')
            continue
        if not isinstance(args, dict):
            problems.append('аргументи не обʼєкт')
            continue
        wrong = [k for k, v in expected.items() if k not in args or not _same(v, args[k])]
        if not wrong:
            return CheckResult('args_match', True, f'{tool}({json.dumps(args, ensure_ascii=False)[:120]})')
        problems.append(', '.join((f'{k}: {args.get(k)!r} замість {expected[k]!r}' for k in wrong)))
    return CheckResult('args_match', False, f'{tool}: ' + '; '.join(problems))

@check('judge')
def _judge(params: dict, case: dict, output: dict) -> CheckResult:
    text = text_of(output)
    if text is None:
        return no_text('judge', output)
    import judge
    criteria = params.get('criteria') or list(judge.RUBRIC)
    verdict = judge.evaluate(case, output, criteria)
    failed = [c for c in verdict.criteria if not c.passed]
    data = {'criteria': [{'id': c.id, 'passed': c.passed, 'reason': c.reason} for c in verdict.criteria], 'overall': verdict.overall, 'model': verdict.model, 'usage': verdict.usage}
    if failed:
        detail = '; '.join((f'{c.id}: {c.reason}' for c in failed))
        return CheckResult('judge', False, detail[:300], data)
    return CheckResult('judge', True, ', '.join((c.id for c in verdict.criteria)), data)
