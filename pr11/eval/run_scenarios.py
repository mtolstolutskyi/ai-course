import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    import httpx
except ImportError:
    import httpx2 as httpx

ROOT = Path(__file__).resolve().parent.parent
PORT = 8771
BASE = f"http://127.0.0.1:{PORT}"
LOG = ROOT / "logs" / "app.jsonl"
OUT = ROOT / "eval" / "scenarios.json"
MOCK = {"LLM_PROVIDER": "mock", "LLM_FALLBACK": "none", "MOCK_FAILURE_RATE": "0", "MOCK_FAIL_FIRST": "0",
        "MOCK_FAILURE_KIND": "unavailable", "MOCK_FIRST_DELAY_MS": "300", "MOCK_DELAY_MS": "15",
        "LLM_TIMEOUT": "15", "LLM_IDLE_TIMEOUT": "6", "LLM_TOTAL_TIMEOUT": "40", "LLM_MAX_ATTEMPTS": "3",
        "RATE_LIMIT_PER_MINUTE": "200", "LLM_MAX_CONCURRENT": "2", "CACHE_ENABLED": "1",
        "CACHE_TTL_SECONDS": "3600", "BUDGET_DAILY_USD": "1.00", "BUDGET_WARN_AT": "0.8", "MOCK_BILLABLE": "1",
        "LOG_FILE": "logs/app.jsonl"}
TERMINAL = {"done", "failed", "cancelled"}


class Server:
    def __init__(self, env: dict, state: str):
        folder = f"state/{state}"
        self.env = {**os.environ, **MOCK, **env, "PYTHONIOENCODING": "utf-8",
                    "CACHE_FILE": f"{folder}/cache.json", "BUDGET_FILE": f"{folder}/budget.json"}

    def __enter__(self):
        self.out = open(ROOT / "eval" / "server.log", "a", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)],
                                     cwd=ROOT, env=self.env, stdout=self.out, stderr=subprocess.STDOUT)
        for _ in range(150):
            try:
                httpx.get(f"{BASE}/api/health", timeout=1)
                return self
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError("сервер не запустився")

    def __exit__(self, *exc):
        self.proc.terminate()
        self.proc.wait()
        self.out.close()


def mark() -> int:
    return len(LOG.read_text(encoding="utf-8").splitlines()) if LOG.exists() else 0


def records(since: int) -> list[dict]:
    time.sleep(0.3)
    return [json.loads(l) for l in LOG.read_text(encoding="utf-8").splitlines()[since:] if l.strip()]


def create(request_id: str = "d01", fresh: bool = False, client: str = "eval") -> httpx.Response:
    return httpx.post(f"{BASE}/api/drafts", json={"request_id": request_id, "client": client, "fresh": fresh}, timeout=10)


def wait(draft_id: str, timeout: float = 90) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        draft = httpx.get(f"{BASE}/api/drafts/{draft_id}", timeout=10).json()
        if draft["status"] in TERMINAL:
            return draft
        time.sleep(0.2)
    raise TimeoutError(draft_id)


def order(request_id: str = "d01", fresh: bool = False) -> tuple[dict, str]:
    response = create(request_id, fresh)
    trace = response.headers.get("x-request-id")
    if response.status_code != 202:
        return {"status": response.status_code, "body": response.json()}, trace
    return wait(response.json()["draft_id"]), trace


def short(draft: dict) -> dict:
    keys = ("draft_id", "request_id", "status", "attempts", "provider", "cached", "cost", "cost_estimated", "error",
            "elapsed", "fallback")
    return {k: draft.get(k) for k in keys if k in draft}


def pick(rows: list[dict], *events: str) -> list[dict]:
    keep = ("ts", "level", "event", "request_id", "draft_id", "attempt", "status", "kind", "provider", "model",
            "queue_wait_s", "first_token_s", "duration_s", "cost_usd", "cost_estimated", "cached", "cache",
            "attempts", "prompt_tokens", "completion_tokens", "spent_usd", "fresh", "prompt_version", "partial_chars",
            "retryable", "pause_s", "after")
    return [{k: r[k] for k in keep if k in r} for r in rows if r.get("event") in events]


def replay(*args: str) -> dict:
    cmd = [sys.executable, "eval/replay.py", "--base", BASE, *args]
    done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return {"cmd": " ".join(args), "stdout": done.stdout.splitlines()[-12:], "stderr": done.stderr.splitlines()[-3:]}


def s01_trace() -> dict:
    with Server({}, "s01"):
        start = mark()
        draft, trace = order("d02")
        rows = [r for r in records(start) if r.get("request_id") == trace]
    return {"draft": short(draft), "x_request_id": trace, "log": pick(rows, "http.request", "draft.created",
            "llm.cache", "llm.attempt.start", "llm.attempt.end", "llm.request", "draft.done")}


def s02_three_attempts() -> dict:
    with Server({"MOCK_FAIL_FIRST": "2", "LLM_BACKOFF_BASE": "0.3"}, "s02"):
        start = mark()
        draft, trace = order("d03", fresh=True)
        rows = [r for r in records(start) if r.get("request_id") == trace]
    return {"draft": short(draft), "log": pick(rows, "llm.attempt.end", "llm.retry", "llm.request", "draft.done")}


def s04_failures() -> dict:
    out = {}
    with Server({"MOCK_FAILURE_RATE": "0.5", "LLM_BACKOFF_BASE": "0.2"}, "s04"):
        drafts = [order(f"d0{1 + i % 8}", fresh=True)[0] for i in range(15)]
        out["unavailable"] = {"done": sum(d["status"] == "done" for d in drafts),
                              "failed": sum(d["status"] == "failed" for d in drafts),
                              "attempts": [d.get("attempts") for d in drafts]}
    with Server({"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "auth"}, "s04"):
        start = mark()
        drafts = [order("d01", fresh=True)[0] for _ in range(3)]
        out["auth"] = {"drafts": [short(d) for d in drafts],
                       "log": pick(records(start), "llm.attempt.end", "draft.failed")[:4]}
    return out


def s05_slow() -> dict:
    with Server({"MOCK_FIRST_DELAY_MS": "3000"}, "s05"):
        slow = [order(f"d0{i}", fresh=True)[0] for i in (1, 2, 3)]
    with Server({}, "s05"):
        fast = [order(f"d0{i}", fresh=True)[0] for i in (4, 5, 6, 7, 8, 1)]
    return {"slow": [d["elapsed"] for d in slow], "fast": [d["elapsed"] for d in fast]}


def s06_queue() -> dict:
    with Server({"LLM_MAX_CONCURRENT": "1"}, "s06"):
        start = mark()
        result = replay("--orders", "6", "--concurrency", "3", "--fresh", "--seed", "2")
        rows = pick(records(start), "llm.attempt.end")
    return {"replay": result, "attempts": [{k: r.get(k) for k in ("draft_id", "queue_wait_s", "first_token_s",
                                                                   "duration_s")} for r in rows]}


def s07_08_cache() -> dict:
    out = {}
    with Server({"CACHE_ENABLED": "0"}, "s07"):
        out["nocache"] = replay("--orders", "20", "--seed", "1", "--out", "eval/replay-nocache.json")
    with Server({"CACHE_ENABLED": "1"}, "s08"):
        start = mark()
        out["cache"] = replay("--orders", "20", "--seed", "1", "--out", "eval/replay-cache.json")
        rows = records(start)
        out["cache_events"] = {e: sum(1 for r in rows if r.get("cache") == e) for e in ("miss", "bypass", "joined")}
        out["cache_events"]["hit"] = sum(1 for r in rows if r.get("event") == "llm.request" and r.get("cached"))
        out["usage"] = httpx.get(f"{BASE}/api/usage").json()["cache"]
    out["compare"] = replay("--compare", "eval/replay-nocache.json", "eval/replay-cache.json")
    return out


def s09_five_at_once() -> dict:
    with Server({"MOCK_FIRST_DELAY_MS": "1500"}, "s09"):
        start = mark()
        ids = []
        threads = [threading.Thread(target=lambda: ids.append(create("d05").json()["draft_id"])) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        drafts = [wait(d) for d in ids]
        rows = records(start)
    return {"drafts": [short(d) for d in drafts],
            "provider_attempts": sum(1 for r in rows if r.get("event") == "llm.attempt.start"),
            "cache": pick(rows, "llm.cache")}


def s10_retry_fresh() -> dict:
    with Server({}, "s10"):
        first = order("d06")[0]
        again = order("d06", fresh=True)[0]
        third = order("d06")[0]
    return {"first": short(first), "fresh": short(again), "plain_after_fresh": short(third)}


def s11_prompt_version() -> dict:
    path = ROOT / "app" / "drafting.py"
    original = path.read_text(encoding="utf-8")
    with Server({}, "s11"):
        before = order("d07")[0]
        version_before = httpx.get(f"{BASE}/api/health").json()["prompt_version"]
    try:
        path.write_text(original.replace("Ти пишеш чернетку", "Ти пишеш коротку чернетку", 1), encoding="utf-8")
        with Server({}, "s11"):
            start = mark()
            after = order("d07")[0]
            version_after = httpx.get(f"{BASE}/api/health").json()["prompt_version"]
            rows = pick(records(start), "llm.cache", "llm.attempt.start")
    finally:
        path.write_text(original, encoding="utf-8")
    return {"before": [version_before, short(before)], "after": [version_after, short(after)], "log": rows}


def s12_ttl() -> dict:
    with Server({"CACHE_TTL_SECONDS": "20"}, "s12"):
        first = order("d08")[0]
        soon = order("d08")[0]
        time.sleep(22)
        late = order("d08")[0]
    return {"first": short(first), "after_2s": short(soon), "after_22s": short(late)}


def s13_15_budget() -> dict:
    out = {}
    env = {"BUDGET_DAILY_USD": "0.0004", "BUDGET_WARN_AT": "0.8"}
    shutil.rmtree(ROOT / "state" / "s13", ignore_errors=True)
    with Server(env, "s13"):
        start = mark()
        steps = []
        for i in range(12):
            draft = order(f"d0{1 + i % 8}", fresh=True)[0]
            usage = httpx.get(f"{BASE}/api/usage").json()["budget"]
            steps.append({"draft": draft["status"], "cost": draft.get("cost"), "spent": usage["spent"],
                          "warning": usage["warning"], "exceeded": usage["exceeded"]})
            if draft["status"] == "failed":
                out["refused"] = short(draft)
                break
        out["steps"] = steps
        out["log"] = pick(records(start), "budget.warning", "budget.exceeded", "llm.budget_refused")
        out["cache_hit_when_exceeded"] = short(order("d01")[0])
        response = create("d02", fresh=True)
        out["http_status_create"] = response.status_code
    with Server(env, "s13"):
        out["after_restart"] = {"usage": httpx.get(f"{BASE}/api/usage").json()["budget"],
                                "draft": short(order("d03", fresh=True)[0])}
    return out


def s16_two_on_remainder() -> dict:
    folder = ROOT / "state" / "s16"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    with Server({}, "s16"):
        one = order("d01", fresh=True)[0]
    remainder = one["cost"] * 1.5
    day = time.strftime("%Y-%m-%d")
    limit = 0.001
    (folder / "budget.json").write_text(json.dumps({"day": day, "spent": limit - remainder, "calls": 1,
                                                    "warned": True}), encoding="utf-8")
    with Server({"BUDGET_DAILY_USD": str(limit), "MOCK_FIRST_DELAY_MS": "1000"}, "s16"):
        result = replay("--orders", "2", "--concurrency", "2", "--fresh", "--seed", "5")
        usage = httpx.get(f"{BASE}/api/usage").json()["budget"]
    return {"cost_one": one["cost"], "remainder_before": remainder, "replay": result, "usage_after": usage}


def s17_real() -> dict:
    env = {"LLM_PROVIDER": "openai", "LLM_FALLBACK": "none", "LLM_MAX_CONCURRENT": "1"}
    with Server(env, "s17"):
        start = mark()
        result = replay("--orders", "10", "--fresh", "--seed", "3")
        rows = pick(records(start), "llm.attempt.end")
    return {"replay": result, "attempts": rows}


def s18_no_usage() -> dict:
    out = {}
    with Server({"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "mid_stream", "LLM_MAX_ATTEMPTS": "1"}, "s18"):
        start = mark()
        out["mid_stream"] = short(order("d04", fresh=True)[0])
        out["mid_stream_log"] = pick(records(start), "llm.attempt.end", "llm.request")
    with Server({"MOCK_FIRST_DELAY_MS": "200", "MOCK_DELAY_MS": "150"}, "s18"):
        start = mark()
        draft = create("d05", fresh=True).json()
        time.sleep(1.5)
        httpx.post(f"{BASE}/api/drafts/{draft['draft_id']}/cancel")
        out["cancelled"] = short(wait(draft["draft_id"]))
        out["cancel_log"] = pick(records(start), "llm.attempt.end", "draft.cancelled")
        out["budget"] = httpx.get(f"{BASE}/api/usage").json()["budget"]
    return out


SCENARIOS = {"01": s01_trace, "02": s02_three_attempts, "04": s04_failures, "05": s05_slow, "06": s06_queue,
             "07-08": s07_08_cache, "09": s09_five_at_once, "10": s10_retry_fresh, "11": s11_prompt_version,
             "12": s12_ttl, "13-15": s13_15_budget, "16": s16_two_on_remainder, "17": s17_real,
             "18": s18_no_usage}


def main() -> None:
    chosen = sys.argv[1].split(",") if len(sys.argv) > 1 else list(SCENARIOS)
    results = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    for name in chosen:
        print(f"== {name}", flush=True)
        try:
            results[name] = SCENARIOS[name]()
        except Exception as error:
            results[name] = {"error": repr(error)}
        print(json.dumps(results[name], ensure_ascii=False)[:600], flush=True)
        OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
