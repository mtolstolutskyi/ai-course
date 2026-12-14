import json

import jsonschema

ROUTES = ["return", "cancel", "status", "other", "multiple", "unclear"]
REASONS = ["not_suitable", "defect", "wrong_item", "damaged"]


def request_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "route": {"type": "string", "enum": ROUTES},
            "order_id": {"type": ["string", "null"], "pattern": r"^\d{5}$"},
            "product": {"type": ["string", "null"]},
            "reason": {"type": ["string", "null"], "enum": REASONS + [None]},
            "quantity": {"type": ["integer", "null"], "minimum": 1, "maximum": 100},
            "needs_operator": {"type": "boolean"},
        },
        "required": ["route", "order_id", "product", "reason", "quantity", "needs_operator"],
        "additionalProperties": False,
    }


class SchemaError(ValueError):
    pass


def validate(raw: str) -> dict:
    try:
        data = json.loads((raw or "").strip().removeprefix("```json").removesuffix("```"))
    except json.JSONDecodeError as error:
        raise SchemaError(f"розбір не є JSON: {error.msg}")
    errors = list(jsonschema.Draft202012Validator(request_schema()).iter_errors(data))
    if errors:
        first = errors[0]
        raise SchemaError(f"розбір не відповідає схемі ({'.'.join(map(str, first.path)) or 'корінь'}): {first.message}")
    return data
