import json
import re

import jsonschema


class SchemaError(Exception):
    pass


def output_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "minLength": 1, "maxLength": 2000},
            "sources": {"type": "array", "items": {"type": "integer", "minimum": 1}, "maxItems": 10},
            "found": {"type": "boolean"},
        },
        "required": ["answer", "sources", "found"],
        "additionalProperties": False,
    }


def _strip_fence(raw: str) -> str:
    text = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return match.group(1) if match else text


def validate(raw: str) -> dict:
    if not raw or not raw.strip():
        raise SchemaError("порожня відповідь")
    try:
        data = json.loads(_strip_fence(raw))
    except json.JSONDecodeError as error:
        raise SchemaError(f"відповідь не є JSON: {error.msg}")
    errors = list(jsonschema.Draft202012Validator(output_schema()).iter_errors(data))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.path) or "корінь"
        raise SchemaError(f"не відповідає схемі ({where}): {first.message}")
    data["sources"] = sorted(set(data["sources"]))
    return data
