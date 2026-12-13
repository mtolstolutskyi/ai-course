import json
import sys
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import extraction, images, llm, rules

SAMPLES = ROOT / "samples"
PAUSE = 4
CRITICAL = ["supplier.iban", "supplier.code", "total"]
SCALAR = ["document_type", "number", "date", "valid_until", "supplier.name", "supplier.code", "supplier.iban",
          "buyer.name", "buyer.code", "total_without_vat", "vat", "total"]
HOMOGLYPHS = str.maketrans("авсеiкмнорстухАВСЕІКМНОРСТУХ", "abceikmhopctyxABCEIKMHOPCTYX")
ITEM_FIELDS = ["name", "unit", "quantity", "price", "amount"]


def load_expected() -> dict:
    expected = json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))
    own = SAMPLES / "own" / "expected.json"
    if own.exists():
        expected.update(json.loads(own.read_text(encoding="utf-8")))
    return expected


def norm(path: str, value):
    if value in (None, ""):
        return None
    last = path.split(".")[-1]
    if last in ("total_without_vat", "vat", "total", "price", "amount", "quantity"):
        return rules.money(value)
    if last == "document_type":
        return "рахунок" if value == "рахунок" else "інший документ"
    if last in ("iban", "code"):
        return str(value).replace(" ", "").upper()
    text = rules.normalize_name(str(value)).replace("—", "-").replace("–", "-")
    if last == "name":
        text = text.translate(HOMOGLYPHS)
    return text


def label(expected, got) -> str:
    if expected is None:
        return "правильно" if got is None else "вигадка"
    if got is None:
        return "пропуск"
    return "правильно" if expected == got else "помилка"


def compare(expected: dict, document: dict | None) -> dict:
    document = document or {}
    marks = {}
    for path in SCALAR:
        marks[path] = label(norm(path, rules.get(expected, path)), norm(path, rules.get(document, path)))
    exp_items, got_items = expected.get("items") or [], document.get("items") or []
    for n in range(max(len(exp_items), len(got_items))):
        e = exp_items[n] if n < len(exp_items) else {}
        g = got_items[n] if n < len(got_items) else {}
        for name in ITEM_FIELDS:
            path = f"items.{n}.{name}"
            marks[path] = label(norm(path, e.get(name)), norm(path, g.get(name)))
    return marks


def caught(path: str, issues: list[dict]) -> bool:
    row = path.rsplit(".", 1)[0] + "." if path.startswith("items.") else None
    for issue in issues:
        if issue["severity"] != "error":
            continue
        if issue["field"] == path or (row and issue["field"].startswith(row)):
            return True
        if path in ("total_without_vat", "vat", "total") and issue["rule"].startswith("arithmetic"):
            return True
        if path.startswith("items.") and issue["rule"] == "arithmetic_total":
            return True
    return False


def run(label_name: str) -> dict:
    cache_file = ROOT / "eval" / f"raw_{label_name}.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    expected = load_expected()
    rows = []
    for name, spec in expected.items():
        if name not in cache:
            content = (SAMPLES / name).read_bytes()
            try:
                result = extraction.process(content)
                cache[name] = {"raw": result.raw, "document": result.document, "image": result.image,
                               "elapsed": result.elapsed, "usage": result.usage, "model": result.model}
            except (images.ImageError, llm.LLMError) as problem:
                detail = getattr(problem, "message", None) or getattr(problem, "user_message", "")
                if isinstance(problem, llm.RateLimited) and "PerDay" in str(problem.detail):
                    print("добовий ліміт вичерпано, зупиняюсь")
                    break
                cache[name] = {"error": type(problem).__name__, "detail": detail}
            cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
            time.sleep(PAUSE)
        entry = cache[name]
        row = {"file": name, "variant": spec["variant"], "expected_decision": spec["expected_decision"],
               "expected_checks": spec["expected_checks"]}
        if "error" in entry:
            row.update(decision="error", error=entry["error"], detail=entry["detail"], marks={}, issues=[])
            if entry["error"] == "ImageError":
                row["decision"] = "reject"
        else:
            issues = [vars(i) for i in rules.check(entry["document"])]
            decision, reasons = extraction.decide(entry["document"], rules.check(entry["document"]))
            marks = compare(spec["fields"], entry["document"])
            row.update(decision=decision, reasons=reasons, issues=issues, marks=marks,
                       fired=sorted({i["rule"] for i in issues if i["severity"] == "error"}),
                       uncaught=[p for p, m in marks.items() if m in ("помилка", "вигадка") and not caught(p, issues)],
                       usage=entry["usage"], elapsed=entry["elapsed"], image=entry["image"])
        rows.append(row)
        print(f"{name:34} {row['decision']:7} exp {row['expected_decision']:7} {row.get('fired', row.get('error'))}", flush=True)
    return {"label": label_name, "model": llm.MODEL, "max_side": images.IMAGE_MAX_SIDE, "rows": rows}


def summary(result: dict) -> dict:
    groups = defaultdict(lambda: defaultdict(int))
    critical = defaultdict(int)
    matrix = defaultdict(int)
    for row in result["rows"]:
        g = groups[row["variant"]]
        g["файлів"] += 1
        for path, mark in row["marks"].items():
            g[mark] += 1
            if path in CRITICAL:
                critical[mark] += 1
        bad = [p for p, m in row["marks"].items() if m in ("помилка", "вигадка")]
        g["спіймано правилами"] += len(bad) - len(row.get("uncaught", []))
        if row["decision"] == "auto":
            g["тихих помилок"] += len(bad)
        g["рішення збіглося"] += row["decision"] == row["expected_decision"]
        g["токени запиту"] += (row.get("usage") or {}).get("prompt_tokens", 0)
        matrix[f"{row['expected_decision']} -> {row['decision']}"] += 1
    return {"за варіантами": {k: dict(v) for k, v in groups.items()}, "критичні поля": dict(critical),
            "матриця рішень": dict(matrix)}


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "base"
    result = run(name)
    result["summary"] = summary(result)
    out = ROOT / "eval" / f"results_{name}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
