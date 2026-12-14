import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from failures import AUTH, BASE, make, wait

CASES = json.loads((ROOT / "eval" / "cases.json").read_text(encoding="utf-8"))


def stream(size: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    return [rng.choice(CASES)["input"] for _ in range(size)]


def run(requests: list[dict], cache: bool, folder: Path, delay_ms: str) -> dict:
    name = "cache" if cache else "nocache"
    log_file, db = folder / f"replay-{name}.jsonl", folder / f"replay-{name}.db"
    for path in (log_file, db):
        if path.exists():
            path.unlink()
    client = make({**BASE, "MOCK_DELAY_MS": delay_ms, "CACHE_TTL_S": "604800" if cache else "0"}, log_file, db)
    durations, origins = [], []
    for payload in requests:
        started = time.monotonic()
        r = client.post("/api/analyses", headers=AUTH, json=payload)
        body = wait(client, r.json()["id"])
        durations.append((time.monotonic() - started) * 1000)
        origins.append(body.get("origin"))
    client.app.state.service.hub.shutdown()
    calls = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    calls = [c for c in calls if c["event"] == "model.call"]
    tokens_in = sum(c.get("tokens_in") or 0 for c in calls)
    tokens_out = sum(c.get("tokens_out") or 0 for c in calls)
    return {"mode": name, "requests": len(requests), "model_calls": len(calls),
            "cache_hits": origins.count("cache"), "total_s": round(sum(durations) / 1000, 2),
            "p50_ms": round(statistics.median(durations)), "max_ms": round(max(durations)),
            "tokens_in": tokens_in, "tokens_out": tokens_out,
            "cost_usd_at_prices": round((tokens_in * 0.10 + tokens_out * 0.40) / 1_000_000, 6)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", type=int, default=40)
    parser.add_argument("--seed", type=int, default=18)
    parser.add_argument("--delay-ms", default="300")
    args = parser.parse_args()
    folder = ROOT / "logs" / "failures"
    folder.mkdir(parents=True, exist_ok=True)
    requests = stream(args.size, args.seed)
    results = [run(requests, True, folder, args.delay_ms), run(requests, False, folder, args.delay_ms)]
    for r in results:
        print(json.dumps(r, ensure_ascii=False))
    out = ROOT / "eval" / "runs" / "replay-cache.json"
    out.write_text(json.dumps({"seed": args.seed, "size": args.size, "delay_ms": args.delay_ms,
                               "distinct_texts": len({r["text"] for r in requests}), "results": results},
                              ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
