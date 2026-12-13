import json

import jsonschema

MONEY = r"^-?\d+\.\d{2}$"
DATE = r"^\d{4}-\d{2}-\d{2}$"


def _nullable(kind: str, pattern: str | None = None) -> dict:
    spec = {"type": [kind, "null"]}
    if pattern:
        spec["pattern"] = pattern
    return spec


def output_schema() -> dict:
    party = {
        "type": "object",
        "properties": {"name": _nullable("string"), "code": _nullable("string", r"^\d{8}$|^\d{10}$")},
        "required": ["name", "code"],
        "additionalProperties": False,
    }
    supplier = json.loads(json.dumps(party))
    supplier["properties"]["iban"] = _nullable("string", r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$")
    supplier["required"].append("iban")
    item = {
        "type": "object",
        "properties": {
            "name": _nullable("string"),
            "unit": _nullable("string"),
            "quantity": _nullable("string", r"^\d+(\.\d+)?$"),
            "price": _nullable("string", MONEY),
            "amount": _nullable("string", MONEY),
        },
        "required": ["name", "unit", "quantity", "price", "amount"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "document_type": {"type": "string", "enum": ["рахунок", "інший документ"]},
            "number": _nullable("string"),
            "date": _nullable("string", DATE),
            "valid_until": _nullable("string", DATE),
            "supplier": supplier,
            "buyer": party,
            "items": {"type": "array", "items": item},
            "total_without_vat": _nullable("string", MONEY),
            "vat": _nullable("string", MONEY),
            "total": _nullable("string", MONEY),
        },
        "required": ["document_type", "number", "date", "valid_until", "supplier", "buyer", "items",
                     "total_without_vat", "vat", "total"],
        "additionalProperties": False,
    }


class SchemaError(ValueError):
    pass


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def validate(raw: str) -> dict:
    try:
        data = json.loads(_strip_fence(raw or ""))
    except json.JSONDecodeError as error:
        raise SchemaError(f"відповідь не є JSON: {error.msg}")
    validator = jsonschema.Draft202012Validator(output_schema())
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        where = ".".join(str(p) for p in first.path) or "корінь"
        raise SchemaError(f"не відповідає схемі ({where}): {first.message}")
    return data
