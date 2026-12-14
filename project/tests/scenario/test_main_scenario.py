import json
from pathlib import Path

import pytest

from conftest import AUTH, wait

CASES = {c["id"]: c for c in json.loads((Path(__file__).parents[2] / "eval" / "cases.json").read_text(encoding="utf-8"))}
PROVIDERS = {"mock": {}, "recorded": {"LLM_PROVIDER": "recorded", "RECORD_MODE": "replay"}}


def run(client, case_id, subject="ai"):
    case = CASES[case_id]
    r = client.post("/api/analyses", headers=AUTH, json={**case["input"], "subject": subject})
    assert r.status_code == 202
    return wait(client, r.json()["id"])


def save(client, analysis_id, card=0, key="k"):
    return client.post("/api/tasks", headers={**AUTH, "Idempotency-Key": key},
                       json={"analysis_id": analysis_id, "card": card})


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_happy_path(make_client, provider):
    client = make_client(**PROVIDERS[provider])
    body = run(client, "n02")
    assert body["status"] == "done", body.get("error")
    assert body["origin"] == provider
    numbers = sorted(n for t in body["result"]["tasks"] for n in t["work_numbers"])
    assert numbers == [5, 6, 8]
    assert all(t["similar_checked"] for t in body["result"]["tasks"])
    assert save(client, body["id"]).status_code == 201


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_insufficient_data(make_client, provider):
    client = make_client(**PROVIDERS[provider])
    body = run(client, "e01")
    assert body["status"] == "done", body.get("error")
    result = body["result"]
    assert result["status"] == "insufficient"
    card = next(t for t in result["tasks"] if 9 in t["work_numbers"])
    assert card["deadline_date"] is None and "deadline" in card["missing"]


@pytest.mark.parametrize("provider", sorted(PROVIDERS))
def test_similar_failure_degrades(make_client, provider):
    client = make_client(EMBED_FAIL="1", **PROVIDERS[provider])
    first = run(client, "n02")
    save(client, first["id"], card=0, key="first")
    body = run(client, "n02")
    assert body["status"] == "done"
    assert body["result"]["tasks"], "картки є навіть без пошуку схожих"
    assert not any(t["similar_checked"] for t in body["result"]["tasks"])
    assert any("схож" in w.lower() for w in body["result"]["warnings"])


def test_not_a_task_saves_nothing(make_client):
    client = make_client(LLM_PROVIDER="recorded", RECORD_MODE="replay")
    body = run(client, "x01", subject="os")
    assert body["status"] == "done", body.get("error")
    assert body["result"]["status"] == "not_a_task" and body["result"]["tasks"] == []
    assert client.get("/api/tasks", headers=AUTH).json() == []
