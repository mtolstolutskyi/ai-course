import argparse
import datetime
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(paths: list[Path]) -> list[dict]:
    records = []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    records.append(json.loads(line))
                except ValueError:
                    print(f"пропущено рядок у {path.name}", file=sys.stderr)
    return sorted(records, key=lambda r: r.get("ts", ""))


def p(values: list[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=20, method="inclusive")[round(q * 20) - 1]


def fmt(values: list[float]) -> str:
    if not values:
        return "-"
    return f"n={len(values)}, p50 {p(values, 0.5):.0f}, p95 {p(values, 0.95):.0f}, max {max(values):.0f}"


def ts(record: dict) -> datetime.datetime:
    return datetime.datetime.fromisoformat(record["ts"])


def stages(records: list[dict]) -> dict[str, list[float]]:
    by_analysis = defaultdict(list)
    for r in records:
        if r.get("analysis_id") and r["event"] in ("analysis.stage", "analysis.done", "analysis.failed"):
            by_analysis[r["analysis_id"]].append(r)
    out = defaultdict(list)
    for rows in by_analysis.values():
        for current, following in zip(rows, rows[1:]):
            if current["event"] == "analysis.stage":
                out[current["stage"]].append((ts(following) - ts(current)).total_seconds() * 1000)
    return out


def report(records: list[dict]) -> dict:
    calls = [r for r in records if r["event"] == "model.call"]
    ok = [r for r in calls if r.get("status") == "ok"]
    errors = [r for r in calls if r.get("status") == "error"]
    finals = [r for r in records if r["event"] in ("analysis.done", "analysis.failed")]
    done = [r for r in finals if r["event"] == "analysis.done"]
    by_request = defaultdict(list)
    for r in records:
        if r.get("request_id"):
            by_request[r["request_id"]].append(r)
    retried = saved_retry = saved_fallback = saved_rules = 0
    for rows in by_request.values():
        first_failed = any(r["event"] == "model.call" and r.get("status") == "error" and r.get("attempt") == 1
                           and r.get("fallback") == "main" for r in rows)
        if not first_failed:
            continue
        retried += 1
        end = next((r for r in rows if r["event"] in ("analysis.done", "analysis.failed")), None)
        if end and end["event"] == "analysis.done":
            origin = end.get("origin")
            if origin == "fallback":
                saved_fallback += 1
            elif origin == "degraded":
                saved_rules += 1
            else:
                saved_retry += 1
    hits = sum(1 for r in records if r["event"] == "cache.hit")
    misses = sum(1 for r in records if r["event"] == "cache.miss")
    cost_by_day = defaultdict(float)
    for r in ok:
        cost_by_day[r["ts"][:10]] += r.get("cost_usd") or 0
    avg_cost = (sum(cost_by_day.values()) / len(ok)) if ok else 0
    return {
        "records": len(records),
        "durations_ms": {
            "analysis_total": fmt([r["duration_ms"] for r in done if r.get("duration_ms") is not None]),
            "model_call_ok": fmt([r["elapsed_ms"] for r in ok]),
            "model_call_error": fmt([r["elapsed_ms"] for r in errors]),
            "embed": fmt([r["elapsed_ms"] for r in records if r["event"] == "similar.embed"]),
            **{f"stage_{k}": fmt(v) for k, v in stages(records).items()},
        },
        "calls_by_model": dict(Counter(f"{r.get('fallback')}:{r.get('model')}:{r.get('status')}" for r in calls)),
        "errors_by_kind": dict(Counter(r.get("kind") for r in errors)),
        "final_by_origin": dict(Counter(r.get("origin") for r in done)),
        "failed_by_kind": dict(Counter(r.get("kind") for r in finals if r["event"] == "analysis.failed")),
        "first_attempt_failed": retried,
        "saved_by_retry": saved_retry,
        "saved_by_fallback": saved_fallback,
        "saved_by_rules": saved_rules,
        "breaker_changes": [f"{r['ts'][11:19]} {r.get('provider')} {r.get('breaker')}"
                            for r in records if r["event"] == "breaker.change"],
        "cache": {"hits": hits, "misses": misses, "hit_rate": round(hits / (hits + misses), 3) if hits + misses else None,
                  "saved_usd_estimate": round(hits * avg_cost, 6)},
        "cost_usd_by_day": {k: round(v, 6) for k, v in sorted(cost_by_day.items())},
        "tokens": {"in": sum(r.get("tokens_in") or 0 for r in ok), "out": sum(r.get("tokens_out") or 0 for r in ok)},
        "user_limit_refusals": sum(1 for r in records if r["event"] == "limit.user"),
        "slowest": [{"request_id": r.get("request_id"), "duration_ms": r.get("duration_ms"), "origin": r.get("origin")}
                    for r in sorted(done, key=lambda r: r.get("duration_ms") or 0, reverse=True)[:3]],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--trace", help="усі записи одного request_id")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    paths = args.paths or sorted((ROOT / "logs").glob("app.jsonl*"))
    records = load(paths)
    if args.trace:
        for r in records:
            if r.get("request_id") == args.trace:
                extra = {k: v for k, v in r.items() if k not in ("ts", "level", "logger", "event", "request_id")}
                print(r["ts"][11:23], r["event"], json.dumps(extra, ensure_ascii=False))
        return
    result = report(records)
    text = json.dumps(result, ensure_ascii=False, indent=1)
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
