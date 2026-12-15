import os
import sys
import time
import uuid

import httpx

TEXT = "Практична робота 4: звіт у pdf прикріпити в Classroom до 28.12, захист на парі."


class Smoke:
    def __init__(self, base: str, token: str) -> None:
        self.client = httpx.Client(base_url=base.rstrip("/"), timeout=60)
        self.auth = {"Authorization": f"Bearer {token}"}
        self.failed = 0

    def step(self, name: str, ok: bool, detail: str = "") -> None:
        print(f"{'ок ' if ok else 'НІ '} {name}" + (f" - {detail}" if detail else ""))
        self.failed += not ok

    def run(self) -> int:
        try:
            return self.checks()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            self.step("звертання до адреси", False, f"{type(exc).__name__}: {exc}")
            return 1

    def checks(self) -> int:
        started = time.monotonic()
        ready = self.client.get("/api/ready")
        self.step("готовність /api/ready", ready.status_code == 200, f"{ready.status_code}, {time.monotonic() - started:.1f} с")
        health = self.client.get("/api/health").json()
        self.step("версія, модель і шаблон у health",
                  all(health.get(k) for k in ("version", "model", "prompt_version")),
                  f"{health.get('version')} {health.get('model')} {health.get('prompt_version')} {health.get('status')}")
        r = self.client.get("/api/tasks")
        self.step("без токена - 401", r.status_code == 401 and r.json().get("error", {}).get("kind") == "unauthorized")
        r = self.client.get("/api/tasks", headers={"Authorization": "Bearer wrong-token-000"})
        self.step("чужий токен - 401", r.status_code == 401)
        today = self.client.get("/api/ui-config", headers=self.auth).json().get("posted_max") or time.strftime("%Y-%m-%d")
        r = self.client.post("/api/analyses", headers=self.auth, json={"subject": "ai", "posted": today, "text": "коротко"})
        self.step("некоректний вхід - 422 validation", r.status_code == 422 and r.json()["error"]["kind"] == "validation",
                  r.headers.get("X-Request-ID", ""))
        r = self.client.post("/api/analyses", headers={**self.auth, "Idempotency-Key": uuid.uuid4().hex},
                             json={"subject": "ai", "posted": today, "text": TEXT, "fresh": True})
        body = r.json()
        self.step("розбір прийнято - 202", r.status_code == 202, body.get("request_id", ""))
        deadline = time.monotonic() + 60
        while body.get("status") in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(1)
            body = self.client.get(f"/api/analyses/{body['id']}", headers=self.auth).json()
        tasks = (body.get("result") or {}).get("tasks", [])
        self.step("основний сценарій на моделі", body.get("status") == "done" and any(4 in t["work_numbers"] for t in tasks),
                  f"{body.get('status')}, origin={body.get('origin')}, термін={tasks[0]['deadline_date'] if tasks else None}")
        page = self.client.get("/")
        self.step("інтерфейс", page.status_code == 200 and "<html" in page.text.lower())
        script = self.client.get("/static/app.js")
        self.step("скрипт інтерфейсу", script.status_code == 200)
        print(f"\nпровалів: {self.failed}")
        return 1 if self.failed else 0


def main() -> int:
    if len(sys.argv) != 2:
        print("використання: SMOKE_TOKEN=<токен> python scripts/smoke.py https://<адреса>", file=sys.stderr)
        return 2
    token = os.getenv("SMOKE_TOKEN", "")
    if not token:
        print("задайте SMOKE_TOKEN у змінній середовища", file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    return Smoke(sys.argv[1], token).run()


if __name__ == "__main__":
    raise SystemExit(main())
