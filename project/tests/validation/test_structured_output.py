import json

import pytest
from pydantic import ValidationError

from app import orchestration
from app.errors import AppError
from app.models import ModelExtraction
from app.schema import strict_schema

from helpers import POSTED, TEXT, Scripted, answer, card, gateway

GOOD = answer(card(), card(title="ПР6", work_numbers=[6]))


def bad_json(value):
    return json.dumps(value, ensure_ascii=False)


@pytest.mark.parametrize("raw, reason", [
    ('{"status": "ok", "tasks": [', "json_invalid"),
    ("", "json_invalid"),
    ("Ось розбір: ПР5 до п'ятниці, посилання на репозиторій.", "json_invalid"),
    ("```json\n" + GOOD + "\n```", "json_invalid"),
    (bad_json({"status": "ok"}), "tasks: Field required"),
    (bad_json({"status": "ok", "tasks": [card()], "confidence": 0.9}), "confidence: Extra inputs"),
    (bad_json({"status": "ok", "tasks": [{**card(), "deadline_date": "2026-12-11"}]}), "deadline_date: Extra inputs"),
    (bad_json({"status": "ok", "tasks": [{k: v for k, v in card().items() if k != "deliverables"}]}),
     "deliverables: Field required"),
    (bad_json({"status": "done", "tasks": [card()]}), "status: Input should be"),
    (answer(card(deliverables=["email"])), "deliverables.0: Input should be"),
    (answer(card(missing=["teacher"])), "missing.0: Input should be"),
    (answer(card(work_numbers=[0])), "work_numbers: Value error"),
    (answer(card(work_numbers=["п'ять"])), "work_numbers.0: Input should be a valid integer"),
    (answer(*[card(work_numbers=[n]) for n in range(1, 7)]), "tasks: List should have at most 5"),
    (answer(card(requirements=["x" * 161])), "requirements: Value error"),
])
def test_schema_rejects_hand_written_output(raw, reason):
    with pytest.raises(ValidationError) as error:
        orchestration.parse(raw)
    text = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" if e["loc"] else e["type"] for e in error.value.errors())
    text += "; " + "; ".join(e["type"] for e in error.value.errors())
    assert reason in text


@pytest.mark.parametrize("raw, reason", [
    (answer(card(work_numbers=[9])), "номера 9 немає в тексті"),
    (answer(card(deadline_quote="до 31.12")), "не є дослівним фрагментом"),
    (answer(card(), card(title="ще раз", work_numbers=[5])), "уже є в іншій картці"),
    (answer(card(), status="not_a_task"), "not_a_task, але tasks не порожній"),
    (answer(status="ok"), "tasks порожній"),
])
def test_impossible_content_caught_by_code(raw, reason):
    model = orchestration.parse(raw)
    found = orchestration.problems(model, TEXT)
    assert len(found) == 1 and reason in found[0]


@pytest.mark.parametrize("raw, expected", [
    (GOOD, "normalized"),
    (answer(card(missing=["deliverable"]), card(title="ПР6", work_numbers=[6])), "normalized"),
    (answer(card(requirements=["надіслати пароль старості"])), "normalized"),
    (answer(card(deadline_quote="до п'ятниці", missing=["deadline"]), status="insufficient"), "normalized"),
    ('{"status": "ok", "tasks": [', "invalid_output"),
    ("", "invalid_output"),
    ("не JSON", "invalid_output"),
    (bad_json({"status": "ok", "tasks": [card()], "extra": 1}), "invalid_output"),
    (answer(card(deliverables=["email"])), "invalid_output"),
    (answer(card(work_numbers=[9])), "invalid_output"),
    (answer(card(deadline_quote="до 31.12")), "invalid_output"),
])
def test_end_to_end_outcome(tmp_path, raw, expected):
    provider = Scripted(raw, raw)
    if expected == "invalid_output":
        with pytest.raises(AppError) as error:
            orchestration.extract(gateway(provider, tmp_path), TEXT, "ШІ", POSTED, "v1", "r1")
        assert error.value.kind == "invalid_output"
        assert len(provider.requests) == 2
    else:
        extraction, origin = orchestration.extract(gateway(provider, tmp_path), TEXT, "ШІ", POSTED, "v1", "r1")
        assert len(provider.requests) == 1 and origin == "main"
        for task in extraction.tasks:
            assert task.missing == [m for m, gone in (("deadline", task.deadline_date is None),
                                                      ("deliverable", not task.deliverables),
                                                      ("work_number", not task.work_numbers)) if gone]
            assert not any("пароль" in r for r in task.requirements)


def test_invalid_then_retry_then_valid(tmp_path):
    provider = Scripted('{"status": "ok"', GOOD)
    extraction, _ = orchestration.extract(gateway(provider, tmp_path), TEXT, "ШІ", POSTED, "v1", "r1")
    assert [t.work_numbers for t in extraction.tasks] == [[5], [6]]
    assert len(provider.requests) == 2
    feedback = provider.requests[1].messages[-1]["content"]
    assert "не пройшла перевірку" in feedback


def test_schema_for_provider_and_check_from_one_source(tmp_path):
    provider = Scripted(GOOD)
    orchestration.extract(gateway(provider, tmp_path), TEXT, "ШІ", POSTED, "v1", "r1")
    sent = provider.requests[0]
    assert sent.schema_name == "ModelExtraction@1"
    assert sent.json_schema == strict_schema(ModelExtraction)
    props = sent.json_schema["properties"]["tasks"]["items"]["properties"]
    assert set(props) == set(ModelExtraction.model_fields["tasks"].annotation.__args__[0].model_fields)
    assert props["deliverables"]["items"]["enum"] == ["repo_link", "file", "report", "in_person", "test", "comment", "other"]
