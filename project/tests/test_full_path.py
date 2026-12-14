import uuid

from conftest import AUTH, today, wait

TEXT = "Нагадую: ПР5 треба здати до 20.12, посилання на репозиторій у коментар до завдання."


def analyse(client, text=TEXT):
    r = client.post("/api/analyses", headers=AUTH, json={"subject": "db", "posted": today(), "text": text})
    assert r.status_code == 202
    return wait(client, r.json()["id"])


def confirm(client, body, key):
    return client.post("/api/tasks", headers={**AUTH, "Idempotency-Key": key}, json=body)


def test_full_path_with_edit(client):
    analysis = analyse(client)
    assert analysis["status"] == "done"
    card = analysis["result"]["tasks"][0]
    assert card["deadline_date"].endswith("-12-20")

    key = uuid.uuid4().hex
    body = {"analysis_id": analysis["id"], "card": 0,
            "edits": {"title": "ПР5 з бази даних", "requirements": ["ER-діаграма"]}}
    first = confirm(client, body, key)
    assert first.status_code == 201
    task = first.json()
    assert task["title"] == "ПР5 з бази даних"
    assert task["edited"] is True
    assert task["original"]["title"] == card["title"]

    again = confirm(client, body, key)
    assert again.status_code == 200
    assert again.json()["id"] == task["id"]

    saved = client.get("/api/tasks", headers=AUTH).json()
    assert [t["id"] for t in saved] == [task["id"]]
    assert saved[0]["requirements"] == ["ER-діаграма"]

    done = client.patch(f"/api/tasks/{task['id']}", headers=AUTH, json={"done": True})
    assert done.status_code == 200
    assert client.get("/api/tasks", headers=AUTH).json()[0]["done"] is True


def test_confirm_requires_idempotency_key(client):
    analysis = analyse(client)
    r = client.post("/api/tasks", headers=AUTH, json={"analysis_id": analysis["id"], "card": 0})
    assert r.status_code == 400
    assert r.json()["error"]["kind"] == "bad_request"


def test_edit_checked_on_server(client):
    analysis = analyse(client)
    body = {"analysis_id": analysis["id"], "card": 0, "edits": {"title": ""}}
    r = confirm(client, body, uuid.uuid4().hex)
    assert r.status_code == 422
    assert client.get("/api/tasks", headers=AUTH).json() == []


def test_failure_path_is_controlled(make_client):
    client = make_client(MOCK_FAILURE_RATE=1, MOCK_FAILURE_KIND="rate_limit")
    analysis = analyse(client)
    assert analysis["status"] == "failed"
    error = analysis["error"]
    assert error["kind"] == "rate_limit"
    assert error["retryable"] is True
    assert error["request_id"]
    r = confirm(client, {"analysis_id": analysis["id"], "card": 0}, uuid.uuid4().hex)
    assert r.status_code == 409
    assert client.get("/api/tasks", headers=AUTH).json() == []


def test_html_in_text_stays_data(client):
    text = "ПР7 <img src=x onerror=alert(1)> здати до 20.12, посилання в коментар."
    analysis = analyse(client, text)
    assert analysis["status"] == "done"
    assert analysis["result"]["tasks"][0]["work_numbers"] == [7]
    script = client.get("/static/app.js").text
    assert "innerHTML" not in script
    assert "insertAdjacentHTML" not in script
