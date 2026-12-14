import os
import time
import uuid

import httpx

NAME = "api"
_client: httpx.Client | None = None
_auth: dict = {}


def setup() -> dict:
    global _client, _auth
    base = os.environ.get("API_URL", "").rstrip("/")
    token = os.environ.get("API_TOKEN", "")
    if not base or not token:
        raise SystemExit("для --target api задайте API_URL і API_TOKEN")
    _client = httpx.Client(base_url=base, timeout=90)
    _auth = {"Authorization": f"Bearer {token}"}
    health = _client.get("/api/health").json()
    return {"provider": health.get("provider"), "model": health.get("model"),
            "prompt_version": health.get("prompt_version"), "url": base, "version": health.get("version")}


def before_case(case: dict) -> None:
    pass


def run(case: dict) -> dict:
    started = time.perf_counter()
    payload = {**case["input"], "fresh": True}
    r = _client.post("/api/analyses", headers={**_auth, "Idempotency-Key": uuid.uuid4().hex}, json=payload)
    body = r.json()
    if r.status_code != 202:
        return {"status": "error", "error": body.get("error", {}), "elapsed": round(time.perf_counter() - started, 3)}
    while body.get("status") in ("queued", "running"):
        time.sleep(1)
        body = _client.get(f"/api/analyses/{body['id']}", headers=_auth).json()
    elapsed = round(time.perf_counter() - started, 3)
    if body["status"] != "done":
        return {"status": "error", "error": body.get("error") or {"kind": body["status"]}, "elapsed": elapsed}
    return {"status": "ok", "result": body["result"], "origin": body.get("origin"), "elapsed": elapsed}
