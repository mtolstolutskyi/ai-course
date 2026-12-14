import uuid

from app.similar import HashEmbedder, cosine

from conftest import AUTH, wait

FIRST = "Практична робота 7 «Нормалізація таблиць»: звіт docx прикріпити в Classroom до 27.11."
MOVED = "Увага, термін практичної роботи 7 переноситься: здати до 04.12, звіт так само в Classroom."


def analyze(client, text, posted="2026-11-20"):
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": posted, "text": text})
    return wait(client, r.json()["id"])


def confirm(client, analysis_id, card=0, replace=None):
    return client.post("/api/tasks", headers={**AUTH, "Idempotency-Key": uuid.uuid4().hex},
                       json={"analysis_id": analysis_id, "card": card, "replace_task_id": replace})


def test_hash_embedder_is_deterministic_and_similar():
    e = HashEmbedder()
    a, b, c = e.embed(["Практична робота 7 нормалізація", "практичну роботу 7 нормалізації", "Лабораторна мережі"])
    assert e.embed(["Практична робота 7 нормалізація"])[0] == a
    assert cosine(a, b) > cosine(a, c)


def test_reschedule_finds_saved_task(client):
    first = analyze(client, FIRST)
    saved = confirm(client, first["id"]).json()
    moved = analyze(client, MOVED, posted="2026-11-25")
    card = moved["result"]["tasks"][0]
    assert card["similar_checked"] is True
    assert card["similar"][0]["task_id"] == saved["id"]
    assert card["similar"][0]["reason"] == "deadline_changed"


def test_replace_updates_existing_task(client):
    first = analyze(client, FIRST)
    saved = confirm(client, first["id"]).json()
    moved = analyze(client, MOVED, posted="2026-11-25")
    updated = confirm(client, moved["id"], replace=saved["id"])
    assert updated.status_code == 200
    tasks = client.get("/api/tasks", headers=AUTH).json()
    assert len(tasks) == 1 and tasks[0]["deadline_date"] == "2026-12-04"


def test_embedder_failure_degrades_to_numbers(make_client):
    client = make_client(EMBED_FAIL="1")
    first = analyze(client, FIRST)
    confirm(client, first["id"])
    moved = analyze(client, MOVED, posted="2026-11-25")
    assert moved["status"] == "done"
    card = moved["result"]["tasks"][0]
    assert card["similar_checked"] is False
    assert card["similar"][0]["reason"] == "deadline_changed"
    assert any("пошук за змістом" in w for w in moved["result"]["warnings"])
    assert client.get("/api/health").json()["extra"]["similar"]["state"] == "degraded"


def test_other_owner_tasks_not_matched(client):
    first = analyze(client, FIRST)
    confirm(client, first["id"])
    other = {"Authorization": "Bearer other-token-456"}
    r = client.post("/api/analyses", headers=other, json={"subject": "db", "posted": "2026-11-25", "text": MOVED})
    body = wait(client, r.json()["id"], headers=other)
    assert body["result"]["tasks"][0]["similar"] == []
