import json
import re

import jsonschema

TOPICS = ["замовлення", "доставка", "оплата", "повернення", "гарантія", "акаунт", "інше"]

ORDER_PATTERN = r"^[0-9]{6}$"


class SchemaError(Exception):
    pass


def output_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "reply": {"type": "string", "minLength": 1, "maxLength": 1500},
            "topic": {"type": "string", "enum": TOPICS},
            "grounded": {"type": "boolean"},
            "needs_clarification": {"type": "boolean"},
            "handoff": {"type": "boolean"},
            "order_number": {"type": ["string", "null"], "pattern": ORDER_PATTERN},
        },
        "required": ["reply", "topic", "grounded", "needs_clarification", "handoff", "order_number"],
        "additionalProperties": False,
    }


def _strip_fence(raw: str) -> str:
    text = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return match.group(1) if match else text


def validate(raw: str, conversation: str = "") -> dict:
    if not raw or not raw.strip():
        raise SchemaError("порожня відповідь")
    try:
        data = json.loads(_strip_fence(raw))
    except json.JSONDecodeError as error:
        raise SchemaError(f"відповідь не є JSON: {error.msg}")
    validator = jsonschema.Draft202012Validator(output_schema())
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.path) or "корінь"
        raise SchemaError(f"не відповідає схемі ({where}): {first.message}")
    number = data["order_number"]
    if number and conversation and number not in conversation:
        raise SchemaError(f"номер замовлення {number} не згадувався в розмові")
    return data
