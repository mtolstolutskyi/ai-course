import json
import os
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
PORT = 8770
BASE = f"http://127.0.0.1:{PORT}"
MOCK = {"LLM_PROVIDER": "mock", "LLM_FALLBACK": "none", "MOCK_FAILURE_RATE": "0", "MOCK_FAIL_FIRST": "0",
        "MOCK_FAILURE_KIND": "unavailable", "MOCK_FIRST_DELAY_MS": "600", "MOCK_DELAY_MS": "40",
        "LLM_TIMEOUT": "15", "LLM_IDLE_TIMEOUT": "6", "LLM_TOTAL_TIMEOUT": "40", "LLM_MAX_ATTEMPTS": "3",
        "RATE_LIMIT_PER_MINUTE": "10", "LLM_MAX_CONCURRENT": "2"}


class Server:
    def __init__(self, env: dict):
        self.env = {**os.environ, **env, "PYTHONIOENCODING": "utf-8"}
        self.log = ROOT / "eval" / "server.log"

    def __enter__(self):
        self.out = open(self.log, "w", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)],
                                     cwd=ROOT, env=self.env, stdout=self.out, stderr=subprocess.STDOUT)
        for _ in range(100):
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

    def journal(self) -> list[str]:
        self.out.flush()
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [l.split(" ", 2)[-1] for l in lines if " gateway " in l or " jobs " in l]


def create(request_id: str = "d01", client: str = "eval") -> httpx.Response:
    return httpx.post(f"{BASE}/api/drafts", json={"request_id": request_id, "client": client}, timeout=10)


def events(draft_id: str, since: int = 0, stop_after: int | None = None) -> list[dict]:
    out = []
    started = time.monotonic()
    headers = {"Last-Event-ID": str(since)} if since else {}
    with httpx.stream("GET", f"{BASE}/api/drafts/{draft_id}/events", headers=headers, timeout=120) as resp:
        event = {}
        for line in resp.iter_lines():
            if line.startswith("id: "):
                event["id"] = int(line[4:])
            elif line.startswith("event: "):
                event["event"] = line[7:]
            elif line.startswith("data: "):
                event["data"] = json.loads(line[6:])
                event["t"] = round(time.monotonic() - started, 2)
                out.append(event)
                event = {}
                if stop_after and len(out) >= stop_after:
                    break
    return out


def summarize(evs: list[dict]) -> dict:
    deltas = [e for e in evs if e["event"] == "delta"]
    statuses = [e["data"] for e in evs if e["event"] == "status"]
    last = evs[-1] if evs else {}
    return {
        "final": last.get("event"),
        "first_delta_s": deltas[0]["t"] if deltas else None,
        "total_s": last.get("t"),
        "deltas": len(deltas),
        "statuses": [{k: v for k, v in s.items() if k in ("status", "attempt", "try", "provider", "fallback", "restart", "detail")}
                     for s in statuses],
        "result": {k: v for k, v in last.get("data", {}).items() if k != "text"},
        "text": (last.get("data", {}).get("text") or "".join(e["data"]["text"] for e in deltas))[:160],
    }


def one(env: dict, request_id: str = "d01") -> dict:
    with Server({**MOCK, **env}) as server:
        draft = create(request_id).json()
        row = summarize(events(draft["draft_id"]))
        snapshot = httpx.get(f"{BASE}/api/drafts/{draft['draft_id']}").json()
        row["snapshot_status"] = snapshot["status"]
        row["journal"] = server.journal()
    return row


def scenario_cancel() -> dict:
    with Server({**MOCK, "MOCK_DELAY_MS": "300"}) as server:
        draft = create().json()
        collected = []
        reader = threading.Thread(target=lambda: collected.extend(events(draft["draft_id"])))
        reader.start()
        time.sleep(2.5)
        first = httpx.post(f"{BASE}/api/drafts/{draft['draft_id']}/cancel")
        reader.join()
        second = httpx.post(f"{BASE}/api/drafts/{draft['draft_id']}/cancel")
        time.sleep(3)
        snapshot = httpx.get(f"{BASE}/api/drafts/{draft['draft_id']}").json()
        done = create("d02").json()
        events(done["draft_id"])
        after_done = httpx.post(f"{BASE}/api/drafts/{done['draft_id']}/cancel")
        unknown = httpx.post(f"{BASE}/api/drafts/nope/cancel")
        return {"під час генерації": [first.status_code, first.json()["status"]],
                "події": summarize(collected),
                "статус через 3 с": snapshot["status"], "текст лишився": len(snapshot["text"]),
                "повторне скасування": [second.status_code, second.json()],
                "скасування завершеної": [after_done.status_code, after_done.json()],
                "невідома": [unknown.status_code, unknown.json()],
                "journal": server.journal()}


def scenario_reload() -> dict:
    with Server({**MOCK, "MOCK_DELAY_MS": "200"}) as server:
        draft = create().json()
        part = events(draft["draft_id"], stop_after=6)
        time.sleep(1.5)
        tail = events(draft["draft_id"], since=part[-1]["id"])
        full = events(draft["draft_id"])
        listed = [d["draft_id"] for d in httpx.get(f"{BASE}/api/drafts").json()]
        text_parts = "".join(e["data"]["text"] for e in part + tail if e["event"] == "delta")
        return {"до відключення подій": len(part), "після Last-Event-ID": len(tail),
                "відкриття з початку подій": len(full), "у переліку": draft["draft_id"] in listed,
                "текст склеєний = фінальний": text_parts == full[-1]["data"]["text"], "final": full[-1]["event"]}


def scenario_burst() -> dict:
    with Server({**MOCK, "MOCK_DELAY_MS": "120", "RATE_LIMIT_PER_MINUTE": "10"}) as server:
        for _ in range(7):
            create(client="burst")
        responses = [create(f"d0{i + 1}", client="burst") for i in range(5)]
        accepted = [r.json()["draft_id"] for r in responses if r.status_code == 202]
        time.sleep(1.5)
        snapshot = [httpx.get(f"{BASE}/api/drafts/{d}").json() for d in accepted]
        running = sum(1 for d in httpx.get(f"{BASE}/api/drafts").json() if d["status"] == "running")
        queued = sum(1 for d in httpx.get(f"{BASE}/api/drafts").json() if d["status"] == "queued")
        limited = [r for r in responses if r.status_code == 429]
        for d in accepted:
            events(d)
        return {"прийнято": len(accepted), "відхилено 429": len(limited),
                "Retry-After": limited[0].headers.get("Retry-After") if limited else None,
                "тіло 429": limited[0].json() if limited else None,
                "через 1,5 с: виконується / у черзі": [running, queued],
                "статуси прийнятих": [s["status"] for s in snapshot],
                "journal": [l for l in server.journal() if "queued" in l or "чекає" in l][:5]}


def scenario_client_limit() -> dict:
    with Server({**MOCK, "RATE_LIMIT_PER_MINUTE": "3"}) as server:
        codes = [create(client="limit").status_code for _ in range(4)]
        limited = create(client="limit")
        retry = int(limited.headers["Retry-After"])
        other = create(client="other").status_code
        time.sleep(retry + 0.5)
        after = create(client="limit").status_code
        return {"4 запити": codes, "Retry-After": retry, "інший клієнт": other, "після паузи": after,
                "тіло": limited.json()}


def scenario_real() -> dict:
    rows = []
    with Server({"LLM_PROVIDER": "openai", "LLM_FALLBACK": "none", "RATE_LIMIT_PER_MINUTE": "30"}) as server:
        for i in range(1, 9):
            draft = create(f"d0{i}", client="real").json()
            row = summarize(events(draft["draft_id"]))
            rows.append({"id": f"d0{i}", "final": row["final"], "first_delta_s": row["first_delta_s"],
                         "total_s": row["total_s"], "deltas": row["deltas"],
                         "server": row["result"].get("elapsed"), "usage": row["result"].get("usage"),
                         "model": row["result"].get("model"), "attempts": row["result"].get("attempts"),
                         "warnings": row["result"].get("warnings"), "kind": row["result"].get("kind"),
                         "text": row["text"]})
            time.sleep(6)
        rows.append({"journal": server.journal()[-12:]})
    return rows


def main():
    only = sys.argv[1:] or None
    path = ROOT / "eval" / "scenarios.json"
    report = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    plan = {
        "01 звичайна": lambda: one({}),
        "02 таймаут спроби": lambda: one({"MOCK_FIRST_DELAY_MS": "4000", "LLM_TIMEOUT": "2", "LLM_MAX_ATTEMPTS": "2"}),
        "03 таймаут бездіяльності": lambda: one({"MOCK_DELAY_MS": "3000", "LLM_IDLE_TIMEOUT": "1.5", "LLM_MAX_ATTEMPTS": "2"}),
        "04 збій, повтор рятує": lambda: one({"MOCK_FAIL_FIRST": "2"}),
        "04b збій 50%": lambda: [one({"MOCK_FAILURE_RATE": "0.5"}, f"d0{i}")["result"] for i in range(1, 6)],
        "05 збій назавжди": lambda: one({"MOCK_FAILURE_RATE": "1"}),
        "06 запасний варіант": lambda: one({"LLM_PROVIDER": "openai", "LLM_API_KEY": "invalid-key", "LLM_FALLBACK": "mock"}),
        "07 auth без повтору": lambda: one({"MOCK_FAILURE_RATE": "1", "MOCK_FAILURE_KIND": "auth"}),
        "08 429 вміщується": lambda: one({"MOCK_FAIL_FIRST": "1", "MOCK_FAILURE_KIND": "rate_limit", "MOCK_RETRY_AFTER": "3"}),
        "08b 429 не вміщується": lambda: one({"MOCK_FAIL_FIRST": "1", "MOCK_FAILURE_KIND": "rate_limit", "MOCK_RETRY_AFTER": "90"}),
        "09 обрив потоку": lambda: one({"MOCK_FAIL_FIRST": "1", "MOCK_FAILURE_KIND": "mid_stream", "MOCK_DELAY_MS": "100"}),
        "10 бюджет часу": lambda: one({"MOCK_FIRST_DELAY_MS": "4000", "LLM_TIMEOUT": "3", "LLM_TOTAL_TIMEOUT": "7", "LLM_MAX_ATTEMPTS": "5"}),
        "11-12 скасування": scenario_cancel,
        "13 перезавантаження": scenario_reload,
        "14 пʼять поспіль": scenario_burst,
        "15 ліміт на клієнта": scenario_client_limit,
        "16 справжній провайдер": scenario_real,
        "17 без ключа": lambda: one({"LLM_API_KEY": ""}),
    }
    for name, run in plan.items():
        if only and not any(name.startswith(o) for o in only):
            continue
        started = time.monotonic()
        report[name] = run()
        print(f"{name}: {time.monotonic() - started:.1f} s", flush=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
