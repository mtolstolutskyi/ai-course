import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

def load(path: Path, since: str | None=None) -> list[dict]:
    records: list[dict] = []
    broken = 0
    with path.open(encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                broken += 1
                continue
            if since and str(record.get('ts', '')) < since:
                continue
            records.append(record)
    if broken:
        print(f'(пропущено рядків, що не розбираються: {broken})', file=sys.stderr)
    return records

def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
    return ordered[index]

def group(records: list[dict], key: str) -> dict:
    groups: dict = defaultdict(list)
    for record in records:
        groups[record.get(key)].append(record)
    return groups

def summary(records: list[dict]) -> None:
    if not records:
        print('записів немає')
        return
    stamps = [r.get('ts', '') for r in records]
    print(f'записів: {len(records)}; від {min(stamps)} до {max(stamps)}')
    print('рівні:', dict(Counter((r.get('level') for r in records))))
    print('події:')
    for event, count in Counter((r.get('event') for r in records)).most_common():
        print(f'  {count:>6}  {event}')

def _attempts(records: list[dict]) -> list[dict]:
    return [r for r in records if r.get('event') == 'llm.attempt.end']

def _requests(records: list[dict]) -> list[dict]:
    return [r for r in records if r.get('event') == 'llm.request']

def _fmt(value, digits: int=2) -> str:
    return '-' if value is None else f'{value:.{digits}f}'

def slow(records: list[dict]) -> None:
    attempts = [r for r in _attempts(records) if r.get('duration_s') is not None]
    durations = [r['duration_s'] for r in attempts]
    if not durations:
        print('спроб немає')
        return
    print(f'спроб: {len(durations)}; тривалість, с: медіана {_fmt(percentile(durations, 0.5))}, p95 {_fmt(percentile(durations, 0.95))}, максимум {_fmt(max(durations))}')
    firsts = [r['first_token_s'] for r in attempts if r.get('first_token_s') is not None]
    if firsts:
        print(f'до першого фрагмента, с: медіана {_fmt(percentile(firsts, 0.5))}, p95 {_fmt(percentile(firsts, 0.95))}')
    waits = [r.get('queue_wait_s') or 0 for r in attempts]
    print(f'очікування в черзі одночасності, с: медіана {_fmt(percentile(waits, 0.5))}, максимум {_fmt(max(waits))}')
    print('найдовші спроби:')
    for r in sorted(attempts, key=lambda r: r['duration_s'], reverse=True)[:10]:
        print(f"  {r['duration_s']:>6.2f} с  черга {_fmt(r.get('queue_wait_s'))}  перший {_fmt(r.get('first_token_s'))}  {r.get('status')}  {r.get('provider')}/{r.get('model')}  спроба {r.get('attempt')}  request {r.get('request_id')}  draft {r.get('draft_id')}")
    print('за провайдером:')
    for provider, rows in group(attempts, 'provider').items():
        values = [r['duration_s'] for r in rows]
        print(f'  {provider}: {len(values)} спроб, медіана {_fmt(percentile(values, 0.5))}, p95 {_fmt(percentile(values, 0.95))}')
    print('за годиною:')
    for hour, rows in sorted(group([{**r, 'hour': r.get('ts', '')[:13]} for r in attempts], 'hour').items()):
        values = [r['duration_s'] for r in rows]
        print(f'  {hour}: {len(values)} спроб, медіана {_fmt(percentile(values, 0.5))}, p95 {_fmt(percentile(values, 0.95))}')

def failed(records: list[dict]) -> None:
    attempts = _attempts(records)
    bad = [r for r in attempts if r.get('status') != 'ok']
    print(f'спроб: {len(attempts)}, невдалих: {len(bad)}')
    for kind, count in Counter((r.get('status') for r in bad)).most_common():
        print(f'  {count:>5}  {kind}')
    final = [r for r in records if r.get('event') == 'draft.failed']
    print(f'чернеток зі збоєм: {len(final)}', dict(Counter((r.get('kind') for r in final))))
    by_draft = group([r for r in attempts if r.get('draft_id')], 'draft_id')
    done = {r.get('draft_id') for r in records if r.get('event') == 'draft.done'}
    first_failed = [d for d, rows in by_draft.items() if any((r.get('attempt') == 1 and r.get('status') != 'ok' for r in rows))]
    saved = [d for d in first_failed if d in done]
    print(f'чернеток з невдалою першою спробою: {len(first_failed)}, з них урятовано повтором: {len(saved)}')
    wasted = [r.get('cost_usd') or 0 for r in bad]
    print(f'вартість невдалих спроб: {sum(wasted):.6f} $ ({sum((1 for w in wasted if w))} спроб з токенами)')

def repeated(records: list[dict]) -> None:
    requests = [r for r in _requests(records) if r.get('key')]
    keys = Counter((r['key'] for r in requests))
    repeats = [(k, n) for k, n in keys.most_common() if n > 1]
    print(f'запитів до шлюзу: {len(requests)}, різних ключів: {len(keys)}, ключів, що повторювалися: {len(repeats)}')
    for key, count in repeats[:10]:
        rows = [r for r in requests if r['key'] == key]
        paid = sum((1 for r in rows if not r.get('cached')))
        print(f"  {key}: {count} разів, з них до провайдера {paid}, звернення {rows[0].get('sample')}")
    multi = [r for r in requests if (r.get('attempts') or 0) > 1]
    print(f'запитів із кількома спробами: {len(multi)}', dict(Counter((r.get('attempts') for r in multi))))
    created = [r for r in records if r.get('event') == 'draft.created']
    bursts = Counter(((r.get('client'), r.get('ts', '')[:16]) for r in created))
    heavy = [(k, n) for k, n in bursts.most_common() if n >= 5]
    print('клієнти з 5+ замовленнями за хвилину:', [f'{c} {m}: {n}' for (c, m), n in heavy[:10]] or 'немає')

def spend(records: list[dict]) -> None:
    attempts = _attempts(records)
    total = sum((r.get('cost_usd') or 0 for r in attempts))
    print(f'вартість усіх спроб: {total:.6f} $')
    for name, key in (('за день', 'day'), ('за модель', 'model'), ('за клієнта', 'client')):
        print(name + ':')
        rows = [{**r, 'day': r.get('ts', '')[:10]} for r in attempts]
        for value, part in sorted(group(rows, key).items(), key=lambda x: str(x[0])):
            cost = sum((r.get('cost_usd') or 0 for r in part))
            tokens_in = sum((r.get('prompt_tokens') or 0 for r in part))
            tokens_out = sum((r.get('completion_tokens') or 0 for r in part))
            print(f'  {value}: {cost:.6f} $, спроб {len(part)}, токенів {tokens_in} / {tokens_out}')
    drafts = [r for r in records if r.get('event') == 'draft.done']
    paid = [r.get('cost_usd') or 0 for r in drafts if not r.get('cached')]
    if paid:
        print(f'чернеток готово: {len(drafts)}, середня вартість без кешу {sum(paid) / len(paid):.6f} $, найдорожча {max(paid):.6f} $')
    failed_cost = sum((r.get('cost_usd') or 0 for r in attempts if r.get('status') != 'ok'))
    fallback_cost = sum((r.get('cost_usd') or 0 for r in attempts if r.get('fallback')))
    if total:
        print(f'частка невдалих спроб у вартості: {failed_cost / total:.1%}, запасного варіанту: {fallback_cost / total:.1%}')
    print(f"спроб без вартості: {sum((1 for r in attempts if r.get('cost_usd') is None))}, з оцінкою: {sum((1 for r in attempts if r.get('cost_estimated')))}")

def cache_report(records: list[dict]) -> None:
    events = Counter((r.get('cache') for r in records if r.get('event') == 'llm.cache'))
    requests = _requests(records)
    hits = [r for r in requests if r.get('cached')]
    misses = events.get('miss', 0)
    bypass = events.get('bypass', 0)
    print(f"влучань: {len(hits)}, промахів: {misses}, обходів (fresh): {bypass}, приєдналися до запиту в польоті: {events.get('joined', 0)}")
    looked = len(hits) + misses
    if looked:
        print(f'частка влучань серед перевірених кешем: {len(hits) / looked:.1%}')
    paid = [r for r in requests if not r.get('cached') and r.get('status') == 'ok' and r.get('cost_usd')]
    average = sum((r['cost_usd'] for r in paid)) / len(paid) if paid else 0
    print(f'заощаджено звертань до провайдера: {len(hits)}, грошей приблизно {len(hits) * average:.6f} $ (середня оплачена чернетка {average:.6f} $)')
    print('найчастіші звернення з кешу:', dict(Counter((r.get('sample') for r in hits)).most_common(5)))
SECTIONS = {'summary': summary, 'slow': slow, 'failed': failed, 'repeated': repeated, 'spend': spend, 'cache': cache_report}

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('log', nargs='?', default='logs/app.jsonl')
    parser.add_argument('--since', help='брати записи від цієї дати/часу (ISO), наприклад 2026-10-23')
    parser.add_argument('--section', choices=['all', *SECTIONS], default='all')
    args = parser.parse_args()
    path = Path(args.log)
    if not path.exists():
        print(f'журналу немає: {path}', file=sys.stderr)
        return 1
    records = load(path, args.since)
    names = list(SECTIONS) if args.section == 'all' else [args.section]
    for name in names:
        print(f'\n=== {name}')
        try:
            SECTIONS[name](records)
        except NotImplementedError as exc:
            print(f'(заготовка: {exc})')
    return 0
if __name__ == '__main__':
    sys.exit(main())
