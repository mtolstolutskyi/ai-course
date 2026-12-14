import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ["RUNS_DIR"] = str(ROOT / "runs" / "checks")

from shop import service

from app import workflow

PORT = 8765
TEXT = json.loads((ROOT / "eval" / "requests.example.json").read_text(encoding="utf-8"))
R = {q["id"]: q for q in TEXT}
report = {}


def http(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def server() -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], cwd=ROOT,
                            env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/customers", timeout=1)
            return proc
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("сервер не запустився")


def returns_in(run: dict) -> int:
    return sum(1 for s in run["steps"] if s["name"] == "create_return" and s["status"] == "ok")


def check_restart_and_repeat():
    proc = server()
    q = R["r01"]
    _, run = http("POST", "/api/requests", {"customer_id": q["customer"], "text": q["text"]})
    first = {"status": run["status"], "pending": run["pending"]}
    proc.terminate()
    proc.wait()
    proc = server()
    _, loaded = http("GET", f"/api/runs/{run['run_id']}")
    _, queue = http("GET", "/api/runs?status=awaiting_approval")
    _, approved = http("POST", f"/api/runs/{run['run_id']}/decision", {"approve": True})
    code2, second = http("POST", f"/api/runs/{run['run_id']}/decision", {"approve": True})
    time.sleep(5)
    _, again = http("POST", "/api/requests", {"customer_id": q["customer"], "text": q["text"]})
    code404, _ = http("GET", "/api/runs/nope")
    code403, _ = http("POST", "/api/requests", {"customer_id": "C-9999", "text": "привіт"})
    code400, _ = http("POST", "/api/requests", {"customer_id": "C-1001", "text": "  "})
    proc.terminate()
    proc.wait()
    report["перезапуск і повтор"] = {
        "до перезапуску": first,
        "після перезапуску": loaded["status"],
        "у черзі оператора": run["run_id"] in [r["run_id"] for r in queue],
        "після підтвердження": approved["status"],
        "return_id": (approved.get("decision") or {}).get("result", {}).get("return_id"),
        "заявок у журналі": returns_in(approved),
        "друге підтвердження": [code2, second.get("detail")],
        "те саме звернення вдруге": [again["status"], again["reply"]],
        "невідомий номер": code404, "невідомий клієнт": code403, "порожній текст": code400,
    }


def check_crash_during_execution():
    service.reset()
    q = R["r05"]
    run = workflow.start(q["text"], q["customer"])
    original = workflow._finish

    def crash(*args, **kwargs):
        raise KeyboardInterrupt("процес зупинено після виконання дії")

    workflow._finish = crash
    try:
        workflow.resume(run.run_id, True)
    except KeyboardInterrupt:
        pass
    workflow._finish = original
    stuck = workflow.store.load(run.run_id)
    cancelled_before = service._state["orders"]["10463"]["status"]
    time.sleep(5)
    done = workflow.resume(run.run_id, True)
    report["збій під час виконання"] = {
        "статус після збою": stuck.status, "замовлення в магазині": cancelled_before,
        "після повторного запуску": done.status,
        "викликів cancel_order": sum(1 for s in done.steps if s.name == "cancel_order"),
        "кроки": [f"{s.kind}:{s.name}:{s.status}" for s in done.steps],
        "відповідь": done.reply,
    }


def check_limits():
    out = {}
    for name, attr, value in (("timeout 1 с", "TIMEOUT", 1.0), ("бюджет 1500 токенів", "TOKEN_BUDGET", 1500)):
        saved = getattr(workflow, attr)
        setattr(workflow, attr, value)
        rows = []
        for rid in ("r01", "r07"):
            service.reset()
            run = workflow.start(R[rid]["text"], R[rid]["customer"])
            rows.append({"id": rid, "status": run.status, "stopped": run.stopped, "steps": len(run.steps),
                         "tokens": sum(run.usage.values()), "auto_seconds": run.elapsed.get("auto"), "reply": run.reply})
            time.sleep(5)
        setattr(workflow, attr, saved)
        out[name] = rows
    report["межі"] = out


def main():
    check_restart_and_repeat()
    check_crash_during_execution()
    check_limits()
    text = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    (ROOT / "eval" / "checks.json").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
